"""Tests for the portable-release launcher and the artifact audit (release/)."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import dotenv
import pytest
import yaml
from fastapi.testclient import TestClient

from backend.version import APP_VERSION
from connector import launcher as connector_launcher
from release import audit_artifact, build_windows
from release import launcher
from tests.test_release_macos import FAKE_GH, _bash


def _args(*argv: str):
    return launcher._argument_parser().parse_args(list(argv))


# ----------------------------------------------------------------------------- connector arguments

def test_connector_argv_defaults_allow_only_this_machines_page():
    assert launcher.connector_argv(_args()) == [
        "--allow-origin", "http://127.0.0.1:8420", "--allow-origin", "http://localhost:8420",
        "--allow-origin", "http://mdv.localhost"]


def test_connector_argv_forwards_connector_options_without_duplicates():
    argv = launcher.connector_argv(_args(
        "--tls-ca", r"C:\ca.pem", "--registry", r"D:\reg.json", "--session-ttl", "600",
        "--allow-origin", "https://validator.example", "--allow-origin", "http://127.0.0.1:8420"))
    assert argv == [
        "--allow-origin", "http://127.0.0.1:8420", "--allow-origin", "http://localhost:8420",
        "--allow-origin", "http://mdv.localhost", "--allow-origin", "https://validator.example",
        "--tls-ca", r"C:\ca.pem", "--registry", r"D:\reg.json", "--session-ttl", "600"]


def test_connector_accepts_launcher_arguments_and_keeps_its_validation(tmp_path):
    argv = launcher.connector_argv(_args("--registry", str(tmp_path / "targets.json")))
    config = connector_launcher.build_config(argv, environ={})
    assert config.allowed_origins == ("http://127.0.0.1:8420", "http://localhost:8420", "http://mdv.localhost")
    assert config.registry_path == (tmp_path / "targets.json").absolute()
    assert config.tls_ca_path is None
    # The connector's own checks still apply to forwarded values.
    with pytest.raises(SystemExit):
        connector_launcher.build_config(
            launcher.connector_argv(_args("--tls-ca", str(tmp_path / "missing.pem"))), environ={})
    with pytest.raises(SystemExit):
        connector_launcher.build_config(
            launcher.connector_argv(_args("--allow-origin", "http://evil.example")), environ={})


def test_backend_flag_is_hidden_from_help():
    assert launcher.RUN_BACKEND_FLAG not in launcher._argument_parser().format_help()


# ----------------------------------------------------------------------------- data location

def test_data_dir_is_per_user_and_matches_registry_default(tmp_path):
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert launcher.data_dir(env) == tmp_path / "MySQLDBAValidator"
    from connector.registry_store import default_registry_path
    assert default_registry_path(env).parent == launcher.data_dir(env)


def test_registry_override_does_not_move_app_data(tmp_path):
    env = {"LOCALAPPDATA": str(tmp_path), "CONNECTOR_TARGET_REGISTRY": str(tmp_path / "elsewhere" / "r.json")}
    assert launcher.data_dir(env) == tmp_path / "MySQLDBAValidator"


# ----------------------------------------------------------------------------- .env isolation

@pytest.fixture
def restore_dotenv(monkeypatch):
    monkeypatch.setattr(dotenv, "load_dotenv", dotenv.load_dotenv)
    for key in ("MDV_TEST_A", "MDV_TEST_B", "MDV_TEST_CWD"):
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_isolate_dotenv_loads_only_the_data_dir_file(tmp_path, restore_dotenv):
    data_env = tmp_path / "data" / ".env"
    data_env.parent.mkdir()
    data_env.write_text("MDV_TEST_A=from-data-dir\nMDV_TEST_B=file\n", encoding="utf-8")
    restore_dotenv.setenv("MDV_TEST_B", "preexisting")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / ".env").write_text("MDV_TEST_CWD=leaked\n", encoding="utf-8")
    restore_dotenv.chdir(cwd)

    assert launcher.isolate_dotenv(data_env) is True
    assert os.environ["MDV_TEST_A"] == "from-data-dir"
    assert os.environ["MDV_TEST_B"] == "preexisting"  # never overrides the environment
    # What backend.main's bare load_dotenv() now does: nothing.
    assert dotenv.load_dotenv() is False
    assert "MDV_TEST_CWD" not in os.environ


def test_isolate_dotenv_without_file_loads_nothing(tmp_path, restore_dotenv):
    (tmp_path / ".env").write_text("MDV_TEST_CWD=leaked\n", encoding="utf-8")
    restore_dotenv.chdir(tmp_path)
    assert launcher.isolate_dotenv(tmp_path / "data" / ".env") is False
    dotenv.load_dotenv()
    assert "MDV_TEST_CWD" not in os.environ


# ----------------------------------------------------------------------------- process helpers

def test_port_in_use_detects_a_bound_loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert launcher.port_in_use(port) is True
    assert launcher.port_in_use(port) is False


def _listen_like_the_app(port: int = 0, host: str = "127.0.0.1") -> socket.socket:
    """A listening socket bound as uvicorn binds the backend and the connector (SO_REUSEADDR)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen()
    return sock


def _run_that_closed_its_connections(port: int = 0) -> int:
    """Serve one connection on ``port`` and stop, the server closing it first as uvicorn does
    (``Connection: close``, shutdown): the port is left with no listener, only TIME_WAIT."""
    with _listen_like_the_app(port) as listener:
        port = listener.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
            conn, _ = listener.accept()
            conn.close()
            client.recv(1)
    return port


def test_port_in_use_detects_a_listener_bound_like_the_app(monkeypatch):
    with _listen_like_the_app() as listener:
        port = listener.getsockname()[1]
        assert launcher.port_in_use(port) is True
        monkeypatch.setattr(launcher, "accepts_connections", lambda *args, **kwargs: False)
        assert launcher.port_in_use(port) is True  # the bind alone refuses it too
        if os.name != "nt":
            # So does a second server's own bind: two instances never share the endpoint.
            # (On Windows SO_REUSEADDR would allow that bind; the plain probe refuses it.)
            with pytest.raises(OSError):
                _listen_like_the_app(port).close()


def test_port_in_use_ignores_connections_a_previous_run_closed():
    port = _run_that_closed_its_connections()
    if os.name != "nt":
        # The state macOS CI showed after a shutdown: no listener, yet a plain bind fails.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as plain, pytest.raises(OSError):
            plain.bind(("127.0.0.1", port))
    assert launcher.port_in_use(port) is False
    with _listen_like_the_app(port):  # and the app's server does start there
        assert launcher.port_in_use(port) is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX probe; Windows keeps the plain bind")
def test_port_in_use_detects_a_server_on_the_wildcard_address():
    with _listen_like_the_app(host="0.0.0.0") as listener:
        assert launcher.port_in_use(listener.getsockname()[1]) is True


class _BackendStarted(Exception):
    """Raised instead of starting the backend child: the launcher got past its port check."""


def _start_backend(*args, **kwargs):
    raise _BackendStarted


@pytest.mark.parametrize("taken", ["backend", "connector"])
def test_console_app_refuses_a_port_another_server_listens_on(taken, monkeypatch, tmp_path, capsys):
    free = _listen_like_the_app()
    free_port = free.getsockname()[1]
    free.close()  # never connected to: nothing left on it
    with _listen_like_the_app() as listener:
        taken_port = listener.getsockname()[1]
        monkeypatch.setattr(launcher, "BACKEND_PORT", taken_port if taken == "backend" else free_port)
        monkeypatch.setattr(launcher, "CONNECTOR_PORT", taken_port if taken == "connector" else free_port)
        monkeypatch.setattr(launcher.subprocess, "Popen", _start_backend)
        assert launcher.run_app(_args("--no-browser"), tmp_path, False) == 3
    assert f"port(s) {taken_port} on 127.0.0.1 already in use" in capsys.readouterr().err


def test_console_app_restarts_right_after_previous_runs_stopped(monkeypatch, tmp_path):
    backend, connector = _run_that_closed_its_connections(), _run_that_closed_its_connections()
    monkeypatch.setattr(launcher, "BACKEND_PORT", backend)
    monkeypatch.setattr(launcher, "CONNECTOR_PORT", connector)
    monkeypatch.setattr(launcher.subprocess, "Popen", _start_backend)
    for _ in range(3):  # each time a run serves, stops, and is started again at once
        with pytest.raises(_BackendStarted):
            launcher.run_app(_args("--no-browser"), tmp_path, False)
        _run_that_closed_its_connections(backend)
        _run_that_closed_its_connections(connector)


def test_windowed_app_restarts_right_after_a_previous_run_stopped(windowed, monkeypatch):
    monkeypatch.setattr(launcher, "BACKEND_PORT", _run_that_closed_its_connections())
    monkeypatch.setattr(launcher, "running_validator_version", lambda: pytest.fail("port wrongly seen in use"))
    monkeypatch.setattr(launcher.subprocess, "Popen", _start_backend)
    with pytest.raises(_BackendStarted):
        launcher.run_windowed(["--no-browser"])
    assert windowed["errors"] == []


def test_backend_command_from_source_runs_this_module():
    command, env = launcher.backend_command()
    assert command[1:] == ["-m", "release.launcher", launcher.RUN_BACKEND_FLAG]
    assert str(launcher.PROJECT_ROOT) in env["PYTHONPATH"].split(os.pathsep)


def test_backend_command_enables_idle_shutdown_only_when_asked(monkeypatch):
    monkeypatch.setenv(launcher.IDLE_SHUTDOWN_ENV, "5")  # inherited value is never passed on
    _command, env = launcher.backend_command()
    assert launcher.IDLE_SHUTDOWN_ENV not in env
    _command, env = launcher.backend_command(900)
    assert env[launcher.IDLE_SHUTDOWN_ENV] == "900"


def test_frozen_backend_always_runs_from_the_console_executable(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")  # the Windows release (macOS: tests/test_release_macos.py)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "MySQL-DBA-Validator.exe"))
    command, _env = launcher.backend_command(900)
    assert command == [str(tmp_path / launcher.CONSOLE_EXE_NAME), launcher.RUN_BACKEND_FLAG]


@pytest.mark.parametrize("value, expected", [("900", 900), ("20", 20), ("0", None), ("-5", None),
                                             ("", None), ("abc", None)])
def test_idle_shutdown_seconds_parsing(value, expected):
    assert launcher.idle_shutdown_seconds({launcher.IDLE_SHUTDOWN_ENV: value}) == expected
    assert launcher.idle_shutdown_seconds({}) is None


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def run_watch(clock, monitor, timeout, steps):
    """Drive watch_idle with a fake clock: each sleep advances it by the next step."""
    stopped = []
    plan = iter(steps)

    def sleep(_tick):
        try:
            step = next(plan)
        except StopIteration:
            raise AssertionError("watch_idle did not stop") from None
        if callable(step):
            step()
        else:
            clock.now += step

    launcher.watch_idle(monitor, lambda: stopped.append(clock.now), timeout, tick=5.0, clock=clock, sleep=sleep)
    return stopped


def test_idle_shutdown_after_timeout_without_heartbeats():
    clock = FakeClock()
    monitor = launcher.IdleMonitor(clock)
    stopped = run_watch(clock, monitor, timeout=900, steps=[5.0] * 200)
    assert stopped == [1900.0]


def test_heartbeats_keep_the_app_alive():
    clock = FakeClock()
    monitor = launcher.IdleMonitor(clock)
    # A heartbeat every 60 s for an hour, then none.
    steps = []
    for _ in range(60):
        steps += [5.0] * 12 + [monitor.touch]
    steps += [5.0] * 200
    stopped = run_watch(clock, monitor, timeout=900, steps=steps)
    assert stopped and stopped[0] >= 1000 + 3600 + 900


def test_throttled_background_tab_does_not_cause_premature_shutdown():
    # Chrome's intensive throttling: timers in a hidden tab run about once a minute,
    # with occasional longer gaps. Heartbeats up to 5 minutes apart stay well inside 15.
    clock = FakeClock()
    monitor = launcher.IdleMonitor(clock)
    steps = []
    for gap in (60, 120, 60, 300, 60, 180, 300, 60) * 3:
        steps += [5.0] * (gap // 5) + [monitor.touch]
    total = sum((60, 120, 60, 300, 60, 180, 300, 60)) * 3
    steps += [5.0] * 200
    stopped = run_watch(clock, monitor, timeout=900, steps=steps)
    assert stopped[0] >= 1000 + total + 900


def test_computer_sleep_is_not_counted_as_idle_time():
    clock = FakeClock()
    monitor = launcher.IdleMonitor(clock)
    # Two hours asleep between two checks: on resume the page has time to send a heartbeat.
    steps = [5.0, 7200.0] + [5.0] * 200
    stopped = run_watch(clock, monitor, timeout=900, steps=steps)
    assert stopped == [1000 + 5 + 7200 + 900]


def test_console_mode_is_the_default_and_windowed_mode_comes_from_the_build_marker(monkeypatch):
    monkeypatch.setattr(sys, "_xoptions", {})
    assert launcher.is_windowed() is False
    monkeypatch.setattr(sys, "_xoptions", {launcher.WINDOWED_XOPTION: True})
    assert launcher.is_windowed() is True
    seen = []
    monkeypatch.setattr(launcher, "run_windowed", lambda argv: seen.append(argv) or 0)
    assert launcher.main(["--no-browser"]) == 0
    assert seen == [["--no-browser"]]


@pytest.fixture
def windowed(monkeypatch, tmp_path):
    """The windowed role with message boxes, browser and ports replaced by recorders."""
    calls = {"errors": [], "browser": [], "popen": []}
    monkeypatch.setattr(launcher, "show_error", lambda message: calls["errors"].append(message))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls["browser"].append(url))
    monkeypatch.setattr(launcher, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(launcher.subprocess, "Popen",
                        lambda *args, **kwargs: calls["popen"].append(args) or pytest.fail("no child expected"))
    return calls


def test_windowed_rejects_connector_options_with_a_visible_message(windowed):
    assert launcher.run_windowed(["--tls-ca", "ca.pem"]) == 2
    assert len(windowed["errors"]) == 1 and "Console" in windowed["errors"][0]
    assert windowed["popen"] == []


def test_windowed_reuses_a_running_validator(windowed, monkeypatch):
    monkeypatch.setattr(launcher, "port_in_use", lambda port: port == launcher.BACKEND_PORT)
    monkeypatch.setattr(launcher, "running_validator_version", lambda: APP_VERSION)
    assert launcher.run_windowed([]) == 0
    assert windowed["browser"] == [launcher.PAGE_URL]
    assert windowed["errors"] == [] and windowed["popen"] == []


@pytest.mark.parametrize("running", ["0.6.0", "0.7.0", "99.0.0"])
def test_windowed_says_when_another_version_is_still_running(windowed, monkeypatch, running):
    """After an update the old copy can still be serving 127.0.0.1:8420 (the windowed app
    stops 15 minutes after its page closes). The new copy must not open the old page."""
    assert running != APP_VERSION
    monkeypatch.setattr(launcher, "port_in_use", lambda port: port == launcher.BACKEND_PORT)
    monkeypatch.setattr(launcher, "running_validator_version", lambda: running)
    assert launcher.run_windowed([]) == 5
    assert windowed["browser"] == [] and windowed["popen"] == []
    assert len(windowed["errors"]) == 1
    message = windowed["errors"][0]
    assert f"{launcher.APP_TITLE} {running} is still running" in message
    assert "console window" in message and "15 minutes" in message


@pytest.mark.parametrize("body, expected", [
    (b'{"status": "ok", "version": "0.8.0", "database": {}}', "0.8.0"),  # v0.7.0 / v0.8.0 shape
    (b'{"status": "ok"}', None),                                          # no version: not ours
    (b'{"status": "ok", "version": 8}', None),
    (b'{"status": "down", "version": "0.8.0"}', None),
    (b"not json", None),
])
def test_running_validator_version_reads_the_health_answer(monkeypatch, body, expected):
    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, url, timeout):
            assert url == f"{launcher.PAGE_URL}/api/health"
            return Answer(body)

    monkeypatch.setattr(launcher.urllib.request, "build_opener", lambda *handlers: Opener())
    assert launcher.running_validator_version() == expected


def test_the_idle_shutdown_in_the_message_matches_the_launcher():
    assert launcher.DEFAULT_IDLE_SHUTDOWN_SECONDS == 15 * 60
    assert "15 minutes" in launcher.other_version_running_message("0.8.0")


def test_windowed_port_taken_by_another_program_is_a_visible_error(windowed, monkeypatch):
    monkeypatch.setattr(launcher, "port_in_use", lambda port: port == launcher.BACKEND_PORT)
    monkeypatch.setattr(launcher, "running_validator_version", lambda: None)
    assert launcher.run_windowed([]) == 3
    assert len(windowed["errors"]) == 1 and "already in use" in windowed["errors"][0]
    assert windowed["browser"] == [] and windowed["popen"] == []


def test_windowed_missing_console_executable_is_a_visible_error(windowed, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")  # the Windows release (macOS: tests/test_release_macos.py)
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "MySQL-DBA-Validator.exe"))
    assert launcher.run_windowed([]) == 4
    assert len(windowed["errors"]) == 1 and launcher.CONSOLE_EXE_NAME in windowed["errors"][0]


def test_windowed_unexpected_failure_is_shown_not_swallowed(windowed, monkeypatch):
    def boom(_argv):
        raise RuntimeError("disk full")

    monkeypatch.setattr(launcher, "run_windowed", boom)
    assert launcher.main_windowed([]) == 1
    assert windowed["errors"] == [f"{launcher.APP_TITLE} could not start: RuntimeError: disk full"]


def test_windowed_backend_failure_and_unexpected_exit_are_visible(monkeypatch, tmp_path):
    errors, browser = [], []
    monkeypatch.setattr(launcher, "show_error", errors.append)
    monkeypatch.setattr(launcher.webbrowser, "open", browser.append)
    monkeypatch.setattr(launcher, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher, "kill_with_parent", lambda child: None)

    class Child:
        def __init__(self, code):
            self.code = code

        def poll(self):
            return self.code

        def wait(self, timeout=None):
            return self.code

    started = []

    def popen(command, **kwargs):
        started.append((command, kwargs))
        return Child(1)

    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    monkeypatch.setattr(launcher, "wait_for_port", lambda port, child, timeout: False)
    assert launcher.run_windowed(["--no-browser"]) == 4
    assert "did not start" in errors[-1] and "backend.log" in errors[-1]
    command, kwargs = started[0]
    assert command[-1] == launcher.RUN_BACKEND_FLAG
    assert kwargs["env"][launcher.IDLE_SHUTDOWN_ENV] == str(launcher.DEFAULT_IDLE_SHUTDOWN_SECONDS)
    if os.name == "nt":
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert kwargs["stdin"] == subprocess.DEVNULL  # Windows: the Job Object ties the child to the launcher
    else:
        assert kwargs["stdin"] == subprocess.PIPE  # POSIX: the parent pipe does
        assert kwargs["env"][launcher.PARENT_PIPE_ENV] == "1"

    monkeypatch.setattr(launcher, "wait_for_port", lambda port, child, timeout: True)
    assert launcher.run_windowed([]) == 1
    assert "stopped unexpectedly" in errors[-1] and browser == [launcher.PAGE_URL]

    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **kwargs: Child(0))
    errors.clear()
    assert launcher.run_windowed(["--no-browser"]) == 0  # idle shutdown: a clean exit, no message
    assert errors == []


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object")
def test_job_object_kills_child_when_launcher_handle_closes():
    import ctypes

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        job = launcher.kill_with_parent(child)
        assert job, "child could not be assigned to a kill-on-close job"
        assert child.poll() is None
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(job))  # what process exit does
        for _ in range(50):
            if child.poll() is not None:
                break
            time.sleep(0.1)
        assert child.poll() is not None
    finally:
        if child.poll() is None:
            child.kill()


# ----------------------------------------------------------------------------- version

def test_each_executable_gets_its_own_version_resource(tmp_path):
    path = tmp_path / "v.txt"
    build_windows.version_resource("1.2.3", path, "MySQL-DBA-Validator Console.exe", "MySQL DBA Validator Console")
    text = path.read_text(encoding="utf-8")
    assert "StringStruct('OriginalFilename', 'MySQL-DBA-Validator Console.exe')" in text
    assert "StringStruct('InternalName', 'MySQL-DBA-Validator Console')" in text
    assert "StringStruct('FileDescription', 'MySQL DBA Validator Console')" in text
    build_windows.version_resource("1.2.3", path)
    assert "StringStruct('OriginalFilename', 'MySQL-DBA-Validator.exe')" in path.read_text(encoding="utf-8")


def test_the_spec_builds_the_engine_and_cargo_builds_the_window():
    spec = (Path(launcher.PROJECT_ROOT) / "release" / "mysql-dba-validator.spec").read_text(encoding="utf-8")
    assert 'name="MySQL-DBA-Validator Console",' in spec and "release.desktop_backend" in spec
    assert spec.count("console=True") == 1 and "console=False" not in spec
    build = (Path(launcher.PROJECT_ROOT) / "release" / "build_windows.py").read_text(encoding="utf-8")
    assert 'app_dir / "MySQL-DBA-Validator.exe"' in build and "target-feature=+crt-static" in build
    assert launcher.CONSOLE_EXE_NAME == audit_artifact.CONSOLE_EXE_NAME == "MySQL-DBA-Validator Console.exe"


def test_single_version_source_used_by_api_and_build():
    from backend.main import app

    assert build_windows.read_version() == APP_VERSION
    assert TestClient(app, base_url="http://127.0.0.1:8420").get("/api/health").json()["version"] == APP_VERSION
    assert app.version == APP_VERSION


def test_tests_and_the_release_build_use_the_same_sqlglot():
    pins = [re.search(r"^sqlglot==(\S+)$", (ROOT / name).read_text(encoding="utf-8"), re.M)
            for name in ("requirements.txt", "release/requirements-build.txt")]
    assert all(pins), "sqlglot must be pinned exactly in both files"
    assert pins[0].group(1) == pins[1].group(1)


# ----------------------------------------------------------------------------- artifact audit

def test_audit_reads_only_secret_valued_env_keys(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("MYSQL_HOST=127.0.0.1\nMYSQL_USER=readonly\nMYSQL_PASSWORD=Sup3r-Secret\n"
                        "API_TOKEN=tok-123456\n# MYSQL_PASSWORD=commented\nEMPTY_SECRET=\n", encoding="utf-8")
    assert audit_artifact.read_env_secrets(env_file) == [
        (".env MYSQL_PASSWORD", "Sup3r-Secret"), (".env API_TOKEN", "tok-123456")]


def test_audit_flags_forbidden_files_secrets_and_missing_entry_points(tmp_path):
    app_dir = tmp_path / "MySQL-DBA-Validator"
    (app_dir / "_internal" / "frontend" / "app").mkdir(parents=True)
    (app_dir / "_internal" / "frontend" / "app" / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    (app_dir / ".env").write_text("X=1", encoding="utf-8")
    (app_dir / "connector-targets.json").write_text("{}", encoding="utf-8")
    (app_dir / "company-ca.pem").write_text("cert", encoding="utf-8")
    (app_dir / "notes.txt").write_text("password is Pa55-Word-77 ok", encoding="utf-8")
    (app_dir / "key.txt").write_text("-----BEGIN RSA PRIVATE KEY-----\n" + "QUJD" * 40 + "\n", encoding="utf-8")
    # The bare header as a library parsing constant is not key material.
    (app_dir / "lib_constant.txt").write_text('_SK_START = b"-----BEGIN OPENSSH PRIVATE KEY-----"', encoding="utf-8")

    findings, _stats = audit_artifact.audit(app_dir, tmp_path / "no.env", ["Pa55-Word-77"])
    text = "\n".join(findings)
    assert "forbidden file (.env file): .env" in text
    assert "connector target registry" in text
    assert "key/certificate file" in text
    assert "--forbid #1 found in notes.txt" in text
    assert "Pa55-Word-77" not in text  # values are never printed
    assert "PEM private key block in key.txt" in text
    assert "lib_constant.txt" not in text
    assert f"required file missing: {audit_artifact.EXE_NAME}" in text
    assert f"required file missing: {audit_artifact.CONSOLE_EXE_NAME}" in text


def _page_files(internal: Path) -> None:
    """The page's built script, stylesheet and favicon, which the audit requires beside
    index.html (release/frontend_files.py)."""
    from release.frontend_files import packaged_frontend_files

    for _, rel in packaged_frontend_files(ROOT):
        if rel != "app/index.html":
            (internal / "frontend" / rel).parent.mkdir(parents=True, exist_ok=True)
            (internal / "frontend" / rel).write_text("", encoding="utf-8")


def test_audit_passes_clean_folder_and_ignores_variable_names(tmp_path):
    app_dir = tmp_path / "app"
    (app_dir / "_internal" / "frontend" / "app").mkdir(parents=True)
    (app_dir / "_internal" / "frontend" / "app" / "index.html").write_text(
        '<input id="password" type="password"> token secret key', encoding="utf-8")
    _page_files(app_dir / "_internal")
    for name in audit_artifact.EXE_NAMES:
        (app_dir / name).write_bytes(b"")
    original = audit_artifact.embedded_entries
    audit_artifact.embedded_entries = lambda _data: iter(())
    try:
        findings, stats = audit_artifact.audit(app_dir, tmp_path / "no.env", [])
    finally:
        audit_artifact.embedded_entries = original
    assert findings == []
    assert stats["files"] == 6  # two executables, the page, its script and stylesheet, the favicon


def test_audit_allows_only_upstream_cargo_registry_paths_in_compiled_binaries(tmp_path, monkeypatch):
    home = r"C:\Users\runneradmin"
    checkout = r"D:\a\repo\repo"
    monkeypatch.setattr(audit_artifact, "machine_paths", lambda: [
        (audit_artifact.HOME_LABEL, home), ("source checkout path", checkout)])
    monkeypatch.setattr(audit_artifact, "embedded_entries", lambda _data: iter(()))
    app_dir = tmp_path / "app"
    internal = app_dir / "_internal"
    (internal / "frontend" / "app").mkdir(parents=True)
    (internal / "frontend" / "app" / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    _page_files(internal)
    for name in audit_artifact.EXE_NAMES:
        (app_dir / name).write_bytes(b"")
    cargo =rb"\.cargo\registry\src\index.crates.io-1949cf8c6b5b557f\pyo3-0.25.1\src\err.rs"
    # Allowed: upstream Rust wheel build paths (both separator styles) inside .pyd/.dll.
    (internal / "_rust.pyd").write_bytes(b"\x00MZ" + home.encode() + cargo + b"\x00")
    (internal / "_rust_notify.dll").write_bytes(home.encode() + b"/.cargo\\registry\\src\\x.rs")
    # Rejected: a genuine home path in a binary, even next to an allowed one.
    (internal / "mixed.pyd").write_bytes(home.encode() + cargo + b"\x00" + home.encode() + rb"\Documents\x")
    # Rejected: the same cargo path outside a compiled binary.
    (internal / "notes.txt").write_bytes(home.encode() + cargo)
    # Rejected: UTF-16 occurrences stay strict.
    (internal / "wide.dll").write_bytes((home + r"\.cargo\registry\x").encode("utf-16-le"))
    # Rejected: the exception never covers the checkout path.
    (internal / "checkout.pyd").write_bytes(checkout.encode() + cargo)
    (internal / "leak.pyd").write_bytes(home.encode() + rb"\AppData\Local\x")

    findings, _stats = audit_artifact.audit(app_dir, tmp_path / "no.env", [])
    text = "\n".join(findings)
    assert "_rust.pyd" not in text
    assert "_rust_notify.dll" not in text
    assert "build user's home folder found in _internal/mixed.pyd" in text
    assert "build user's home folder found in _internal/notes.txt" in text
    assert "build user's home folder found in _internal/wide.dll" in text
    assert "source checkout path found in _internal/checkout.pyd" in text
    assert "build user's home folder found in _internal/leak.pyd" in text
    assert len(findings) == 5


# ----------------------------------------------------------------------------- release workflow

ROOT = Path(__file__).resolve().parent.parent

# A stand-in for "python" that records each call and fails the one named in FAKE_FAIL.
FAKE_PYTHON = """
import os, sys
args = sys.argv[1:]
kind = "pytest" if args[:2] == ["-m", "pytest"] else " ".join(args[:3])
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(kind + "\\n")
sys.exit(1 if kind == os.environ.get("FAKE_FAIL") else 0)
"""


def _powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


def _run_windows_test_step(tmp_path: Path, fail: str) -> tuple[int, list[str]]:
    """Run the workflow's "Test suite" script the way the runner runs a pwsh step."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["windows-x64"]
    assert job["defaults"]["run"]["shell"] == "pwsh"
    step = next(s for s in job["steps"] if s.get("name") == "Test suite")
    assert "shell" not in step and "continue-on-error" not in step
    # GitHub's pwsh wrapper: stop on cmdlet errors, then exit with the last exit code.
    script = tmp_path / "step.ps1"
    script.write_text("$ErrorActionPreference = 'stop'\n" + step["run"]
                      + "\nif ((Test-Path -LiteralPath variable:\\LASTEXITCODE)) { exit $LASTEXITCODE }\n",
                      encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fake_python.py").write_text(FAKE_PYTHON, encoding="utf-8")
    if os.name == "nt":
        (bin_dir / "python.cmd").write_text(f'@"{sys.executable}" "{bin_dir / "fake_python.py"}" %*\n',
                                            encoding="utf-8")
    else:
        fake = bin_dir / "python"
        fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "fake_python.py"}" "$@"\n',
                        encoding="utf-8")
        fake.chmod(0o755)
    log = tmp_path / "calls.txt"
    log.touch()
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               FAKE_LOG=str(log), FAKE_FAIL=fail)
    proc = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", f". '{script}'"],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, log.read_text(encoding="utf-8").splitlines()


@pytest.mark.skipif(_powershell() is None, reason="needs PowerShell to run the workflow step")
@pytest.mark.parametrize("fail, code, calls", [
    ("none", 0, ["-m pip install", "pytest", "-m pip check"]),
    ("pytest", 1, ["-m pip install", "pytest"]),
    ("-m pip install", 1, ["-m pip install"]),
    ("-m pip check", 1, ["-m pip install", "pytest", "-m pip check"]),
])
def test_windows_test_step_fails_when_any_command_fails(tmp_path, fail, code, calls):
    """A failing pytest (or install) must fail the step even though later commands succeed."""
    returncode, made = _run_windows_test_step(tmp_path, fail)
    assert returncode == code
    assert made == calls


# ----------------------------------------------------------------------------- Windows draft release

def _windows_workflow():
    return yaml.safe_load((ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8"))


def test_windows_build_job_runs_tests_and_build_with_a_read_only_token():
    workflow = _windows_workflow()
    build = workflow["jobs"]["windows-x64"]
    assert workflow["permissions"] == {"contents": "read"} and build["permissions"] == {"contents": "read"}
    checkout = [s for s in build["steps"] if s.get("uses", "").startswith("actions/checkout")]
    assert len(checkout) == 1 and checkout[0]["with"]["persist-credentials"] is False
    dumped = yaml.safe_dump(build)
    assert "gh release" not in dumped and "github.token" not in dumped and "secrets." not in dumped
    # Release gates unchanged, in order, and the tested files are what is handed on.
    names = [s.get("name", s.get("uses", "")) for s in build["steps"]]
    upload_name = next(n for n in names if n.startswith("actions/upload-artifact@"))
    order = ["Tag matches backend/version.py", "Test suite", "Build portable release",
             "Smoke-test the built artifact", "Build the installer", "Test the installer (install, upgrade, uninstall)",
             upload_name]
    assert [names.index(item) for item in order] == sorted(names.index(item) for item in order)
    for step in build["steps"]:  # every action in this job, the upload steps included, is pinned to a commit
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
    upload = build["steps"][names.index(upload_name)]
    assert upload["with"] == {"name": "windows-x64-release", "path": "dist/*-setup.exe\ndist/*-setup.exe.sha256\n",
                              "if-no-files-found": "error"}
    runs = {s["name"]: s["run"] for s in build["steps"] if "run" in s}
    assert runs["Build the installer"] == "python release/build_installer.py"
    assert runs["Test the installer (install, upgrade, uninstall)"].startswith("python release/smoke_test_installer.py ")


def test_windows_draft_release_job_only_checks_the_tested_artifact_and_creates_the_draft():
    job = _windows_workflow()["jobs"]["draft-release"]
    assert job["needs"] == "windows-x64"
    assert job["if"] == "startsWith(github.ref, 'refs/tags/v')"  # no always(): skipped if the build failed
    assert job["permissions"] == {"contents": "write"} and "environment" not in job
    download, check = job["steps"]
    assert re.fullmatch(r"actions/download-artifact@[0-9a-f]{40}", download["uses"])
    assert download["with"]["name"] == "windows-x64-release"
    assert "secrets." not in yaml.safe_dump(job) and "${{" not in check["run"]  # values come in through env
    commands = "\n".join(line for line in check["run"].splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("python", "pip ", "checkout", "--clobber", "gh release upload", "eval"):
        assert forbidden not in commands, forbidden
    assert commands.count("gh release create") == 1 and "--draft" in commands
    created = commands.index("gh release create")
    assert all(commands.index(item) < created for item in ("ls -A", "cmp -s", "shasum -a 256 -c", 'head -c 2'))


WINDOWS_ZIP = "MySQL-DBA-Validator-v9.9.9-windows-x64.zip"


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("MySQL-DBA-Validator-v9.9.9-windows-x64/README.txt", "hello\n" * 100)
    return buffer.getvalue()


def _windows_checksum(data: bytes, name: str = WINDOWS_ZIP, newline: str = "\n") -> bytes:
    return f"{hashlib.sha256(data).hexdigest()}  {name}{newline}".encode()


def _run_draft_release(tmp_path: Path, files: dict[str, bytes]) -> tuple[int, list[str]]:
    """Run the draft-release script with a fake gh against the given downloaded files."""
    step = _windows_workflow()["jobs"]["draft-release"]["steps"][-1]
    folder = tmp_path / "windows-release"
    folder.mkdir()
    for name, data in files.items():
        (folder / name).write_bytes(data)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_bytes(FAKE_GH.replace("calls.txt", '"$CALLS"').encode())
    (bin_dir / "gh").chmod(0o755)
    prelude = ('export PATH="$PWD/bin:$PATH"\n'
               'command -v shasum > /dev/null || shasum() { sha256sum "${@:3}"; }\n'  # Git for Windows
               # Some Git for Windows builds ship no unzip: do the same integrity test with zipfile.
               'command -v unzip > /dev/null || unzip() { "$PYTHON" -c "import sys, zipfile; '
               'sys.exit(1 if zipfile.ZipFile(sys.argv[1]).testzip() else 0)" "${@: -1}"; }\n')
    (tmp_path / "step.sh").write_bytes((prelude + step["run"]).encode())
    calls = tmp_path / "calls.txt"
    env = dict(os.environ, TAG="v9.9.9", CALLS=str(calls), PYTHON=sys.executable)
    proc = subprocess.run([_bash(), "step.sh"], cwd=tmp_path, env=env, capture_output=True, timeout=60)
    if proc.returncode:
        print(proc.stderr.decode(errors="replace"))  # pytest shows this when the test fails
    return proc.returncode, calls.read_text().splitlines() if calls.exists() else []


WINDOWS_SETUP = "MySQL-DBA-Validator-v9.9.9-windows-x64-setup.exe"
SETUP_BYTES = b"MZ" + bytes(range(256)) * 8


def _good() -> dict[str, bytes]:
    return {WINDOWS_SETUP: SETUP_BYTES, WINDOWS_SETUP + ".sha256": _windows_checksum(SETUP_BYTES, WINDOWS_SETUP)}


@pytest.mark.skipif(_bash() is None, reason="needs bash to run the workflow script")
def test_windows_draft_release_publishes_the_setup_file_only(tmp_path):
    code, calls = _run_draft_release(tmp_path, _good())
    assert code == 0
    digest = hashlib.sha256(SETUP_BYTES).hexdigest()
    assert calls == [f"release create v9.9.9 {WINDOWS_SETUP} --draft --title MySQL DBA Validator v9.9.9 --notes "
                     "Windows x64 desktop application (setup file, current user, no administrator rights). "
                     f"Unsigned: Windows SmartScreen may warn. SHA-256: {digest}"]


def _without(name: str) -> dict[str, bytes]:
    files = _good()
    del files[name]
    return files


def _changed(**changes: bytes) -> dict[str, bytes]:
    files = _good()
    for name, data in changes.items():
        files[{"setup_sum": WINDOWS_SETUP + ".sha256", "setup": WINDOWS_SETUP}[name]] = data
    return files


_OLD_SETUP = WINDOWS_SETUP.replace("9.9.9", "9.9.8")
_BAD = {
    "no-setup": _without(WINDOWS_SETUP),
    "no-setup-checksum": _without(WINDOWS_SETUP + ".sha256"),
    "extra-file": {**_good(), "other.txt": b"x"},
    "stray-zip": {**_good(), WINDOWS_ZIP: _zip_bytes(), WINDOWS_ZIP + ".sha256": _windows_checksum(_zip_bytes())},
    "setup-of-another-version": {_OLD_SETUP: SETUP_BYTES,
                                 _OLD_SETUP + ".sha256": _windows_checksum(SETUP_BYTES, _OLD_SETUP)},
    "no-newline": _changed(setup_sum=_windows_checksum(SETUP_BYTES, WINDOWS_SETUP, "")),
    "crlf-checksum": _changed(setup_sum=_windows_checksum(SETUP_BYTES, WINDOWS_SETUP, "\r\n")),
    "uppercase-checksum": _changed(setup_sum=_windows_checksum(SETUP_BYTES, WINDOWS_SETUP).upper()),
    "two-lines": _changed(setup_sum=_windows_checksum(SETUP_BYTES, WINDOWS_SETUP) + _windows_checksum(b"x", "x.zip")),
    "checksum-of-another-file": _changed(setup_sum=_windows_checksum(SETUP_BYTES, WINDOWS_ZIP)),
    "checksum-mismatch": _changed(setup=SETUP_BYTES + b"x"),
    "setup-is-not-a-program": _changed(setup=b"#!/bin/sh\n", setup_sum=_windows_checksum(b"#!/bin/sh\n", WINDOWS_SETUP)),
}


@pytest.mark.skipif(_bash() is None, reason="needs bash to run the workflow script")
@pytest.mark.parametrize("files", list(_BAD.values()), ids=list(_BAD))
def test_windows_draft_release_creates_nothing_unless_everything_matches(tmp_path, files):
    code, calls = _run_draft_release(tmp_path, files)
    assert code != 0
    assert calls == []


# ---------------------------------------------------------------- PR package check (package-check.yml)


def _package_check():
    return yaml.safe_load((ROOT / ".github" / "workflows" / "package-check.yml").read_text(encoding="utf-8"))


def _release_scripts(job) -> list[str]:
    """The release/*.py scripts a job runs, in order (the packaging, audit and smoke-test logic).

    Steps that run only after a failure (diagnostics) are not part of the validation."""
    runs = [step.get("run", "") for step in job["steps"] if "failure()" not in str(step.get("if", ""))]
    return re.findall(r"release/(\w+)\.py", "\n".join(runs))


def test_package_check_runs_only_when_ci_calls_it_with_a_read_only_token():
    workflow = _package_check()
    # PyYAML reads the "on" key as True. No trigger of its own: ci.yml calls it, and only
    # for the platforms the change can affect (tests/test_ci_changes.py).
    assert set(workflow[True]) == {"workflow_call"}
    assert set(workflow[True]["workflow_call"]) == {"inputs"}  # it takes no secrets
    assert workflow["permissions"] == {"contents": "read"}
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert set(ci[True]) == {"pull_request", "push"}  # no pull_request_target, no tags
    assert ci["permissions"] == {"contents": "read"}
    assert set(ci["jobs"]["package"]) == {"name", "needs", "if", "uses", "with"}  # no secrets passed
    for name, job in workflow["jobs"].items():
        assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}, name
        assert "environment" not in job and job["if"] == f"inputs.{name}", name
        dumped = yaml.safe_dump(job)
        for forbidden in ("secrets.", "vars.", "github.token", "gh release", "upload-artifact",
                          "build_macos.py sign", "notarize", "staple", "build_macos.py dmg", "codesign"):
            assert forbidden not in dumped, (name, forbidden)
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), (name, step["uses"])
            if step.get("uses", "").startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False


@pytest.mark.parametrize("package_job, release_file, release_job", [
    ("windows", "release-windows.yml", "windows-x64"),
    ("macos", "release-macos.yml", "build-test"),
])
def test_package_check_builds_and_smoke_tests_like_the_release(package_job, release_file, release_job):
    package = _package_check()["jobs"][package_job]
    release = yaml.safe_load((ROOT / ".github" / "workflows" / release_file).read_text(encoding="utf-8"))
    release = release["jobs"][release_job]
    assert package["runs-on"] == release["runs-on"]
    # The same packaging, audit and smoke-test scripts as the release build, in the same
    # order (the release job also runs the test suite and its skip check first).
    packaging = [s for s in _release_scripts(release) if s != "check_pytest_skips"]
    assert _release_scripts(package) == packaging
    # Windows: the installer is built and tested from the already smoke-tested folder, last.
    tail = (["smoke_test_artifact", "build_installer", "smoke_test_installer", "smoke_test_update"]
            if package_job == "windows" else None)
    assert packaging[-4:] == tail if tail else packaging[-1].startswith("smoke_test_")


def test_the_release_artifact_holds_nothing_built_only_for_testing(tmp_path):
    """The zip and its checksum are test inputs; the draft job refuses anything extra."""
    build = _windows_workflow()["jobs"]["windows-x64"]
    upload = next(s for s in build["steps"] if s.get("with", {}).get("name") == "windows-x64-release")
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in (WINDOWS_ZIP, WINDOWS_ZIP + ".sha256", WINDOWS_SETUP, WINDOWS_SETUP + ".sha256"):
        (dist / name).write_bytes(b"x")
    picked = {p.name for pattern in upload["with"]["path"].split() for p in tmp_path.glob(pattern)}
    assert picked == set(_good())
