"""Applying a downloaded update (backend.update_apply, POST /api/update-apply and
/api/update-check, and the launcher's part). Nothing is started or installed: os.startfile
is replaced in every test."""

from __future__ import annotations

import hashlib
import inspect
import io
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

import backend.update_apply as update_apply
import backend.update_check as update_check
import backend.update_download as update_download
import release.launcher as launcher
from backend.main import app

client = TestClient(app, base_url="http://127.0.0.1:8420")
OWN_PAGE = {"Origin": "http://127.0.0.1:8420"}
VERSION = "99.0.0"
TOP = f"MySQL-DBA-Validator-v{VERSION}-windows-x64"


def zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{TOP}/{update_download.APP_EXE}", b"MZ app")
        archive.writestr(f"{TOP}/_internal/library.dll", b"MZ library")
        archive.writestr(f"{TOP}/README.txt", b"read me")
    return buffer.getvalue()


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A frozen Windows copy in tmp_path with a verified download ready."""
    started, marked, stopped = [], [], []
    folder = tmp_path / "apps" / "current"
    folder.mkdir(parents=True)
    (folder / update_download.APP_EXE).write_bytes(b"MZ old")
    monkeypatch.setattr(update_apply, "app_folder", lambda: folder)
    monkeypatch.setattr(update_apply, "installed_edition", lambda: False)
    monkeypatch.setattr(update_apply, "_dll_directory", lambda path: None)
    monkeypatch.setattr(update_apply.os, "startfile", lambda program, operation, arguments, cwd: started.append(
        (program, operation, arguments, cwd, dict(os.environ))), raising=False)
    monkeypatch.setattr(update_download, "mark_from_internet", lambda path, url: marked.append(path.name))
    monkeypatch.setattr(update_check, "in_app_download_supported", lambda: True)
    monkeypatch.setattr(app.state, "request_shutdown", lambda: stopped.append(True), raising=False)

    def ready(name=f"{TOP}.zip", body=None, sha256=None):
        body = zip_bytes() if body is None else body
        path = tmp_path / name
        path.write_bytes(body)
        monkeypatch.setattr(update_download, "_state", {
            "stage": "ready", "version": VERSION, "name": name, "path": str(path), "file": name,
            "sha256": sha256 or hashlib.sha256(body).hexdigest()})
        return path

    class World:
        pass

    result = World()
    result.ready, result.started, result.marked, result.stopped = ready, started, marked, stopped
    result.folder, result.tmp = folder, tmp_path
    return result


def apply_now(**kwargs):
    return client.post("/api/update-apply", headers=OWN_PAGE, **kwargs)


def snapshot_files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_portable_unpacks_beside_the_running_folder_marks_and_starts_the_new_copy(world):
    world.ready()
    old = snapshot_files(world.folder)
    response = apply_now()
    assert response.json() == {"stage": "applied", "kind": "portable"} and world.stopped == [True]
    new = world.folder.parent / TOP
    program, operation, arguments, cwd, _ = world.started[0]
    assert (program, operation, arguments, cwd) == (str(new / update_download.APP_EXE), "open", "--after-update", str(new))
    assert sorted(world.marked) == sorted([update_download.APP_EXE, "library.dll"])
    assert snapshot_files(world.folder) == old  # the way back
    assert [p.name for p in world.folder.parent.iterdir() if p.name.startswith(".")] == []


def test_a_setup_copy_starts_the_verified_setup_file_with_no_arguments(world, monkeypatch):
    monkeypatch.setattr(update_apply, "installed_edition", lambda: True)
    path = world.ready(name=f"{TOP}-setup.exe", body=b"MZ setup")
    assert apply_now().json() == {"stage": "applied", "kind": "setup"}
    program, operation, arguments, _, _ = world.started[0]
    assert (program, operation, arguments) == (str(path), "open", "")


def test_the_new_process_gets_none_of_the_apps_private_settings(world, monkeypatch):
    monkeypatch.setenv("MYSQL_PASSWORD", "from-dot-env")
    monkeypatch.setenv("MDV_IDLE_SHUTDOWN_SECONDS", "900")
    monkeypatch.setattr(app.state, "private_environment", ("MYSQL_PASSWORD",), raising=False)
    world.ready()
    assert apply_now().status_code == 200
    seen = world.started[0][4]
    assert "MYSQL_PASSWORD" not in seen and "MDV_IDLE_SHUTDOWN_SECONDS" not in seen
    assert seen["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_a_file_changed_after_verification_is_not_started(world):
    world.ready().write_bytes(b"MZ something else")
    response = apply_now()
    assert response.status_code == 409 and response.json()["message"] == update_apply.MESSAGES["digest"]
    assert world.started == [] and world.stopped == []
    assert response.json()["stage"] == "failed"
    assert update_download.snapshot()["stage"] == "failed" and not (world.tmp / f"{TOP}.zip").exists()


def test_a_download_that_was_removed_is_offered_again(world):
    world.ready().unlink()
    assert apply_now().json()["stage"] == "failed" and world.started == []


def test_a_refused_start_keeps_the_app_running_and_allows_a_retry(world, monkeypatch):
    monkeypatch.setenv("MYSQL_PASSWORD", "from-dot-env")
    monkeypatch.setattr(app.state, "private_environment", ("MYSQL_PASSWORD",), raising=False)

    def declined(*args, **kwargs):
        raise OSError(1223, "cancelled by the user")

    world.ready()
    monkeypatch.setattr(update_apply.os, "startfile", declined, raising=False)
    assert apply_now().json()["message"] == update_apply.MESSAGES["start"]
    assert world.stopped == [] and not (world.folder.parent / TOP).exists()
    assert os.environ["MYSQL_PASSWORD"] == "from-dot-env"
    assert update_download.snapshot()["stage"] == "ready"


def test_an_existing_new_version_folder_is_never_touched(world):
    existing = world.folder.parent / TOP
    existing.mkdir()
    (existing / "keep.txt").write_text("mine")
    world.ready()
    assert apply_now().json()["message"] == update_apply.MESSAGES["exists"]
    assert snapshot_files(existing) == {"keep.txt": b"mine"} and world.started == []


def test_a_failed_extraction_leaves_no_folder_behind(world, monkeypatch):
    def fail(path, url):
        raise update_download.UpdateFailure("mark")

    world.ready()
    monkeypatch.setattr(update_download, "mark_from_internet", fail)
    assert apply_now().json()["message"] == update_apply.MESSAGES["folder"]
    assert [p.name for p in world.folder.parent.iterdir()] == ["current"]


def test_only_one_apply_at_a_time_and_no_download_or_cancel_during_it(world):
    world.ready()
    assert update_download.claim_ready() is not None
    assert apply_now().json()["message"] == update_apply.MESSAGES["not_ready"]
    assert update_download.start({"version": VERSION, "size": 1}) is False
    update_download.cancel()
    assert update_download.snapshot()["stage"] == "applying" and world.started == []


def test_the_snapshot_keeps_the_path_and_digest_private(world):
    world.ready()
    assert set(update_download.snapshot()) == {"stage", "version", "file"}


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://evil.example"}, {"Origin": "null"}])
def test_other_callers_cannot_apply_or_check(world, headers):
    world.ready()
    for path in ("/api/update-apply", "/api/update-check"):
        assert client.post(path, headers=headers).status_code == 403
    assert world.started == []


def test_the_console_app_cannot_apply(world, monkeypatch):
    monkeypatch.delattr(app.state, "request_shutdown")  # only the windowed app sets it
    world.ready()
    assert apply_now().status_code == 409 and world.started == []


def test_apply_takes_nothing_from_the_request(world):
    world.ready()
    response = apply_now(json={"path": "C:\\Windows\\System32\\cmd.exe", "url": "https://evil.example"})
    assert response.status_code == 200
    assert world.started[0][0].startswith(str(world.folder.parent / TOP))


def release_answer(monkeypatch, answers):
    calls = []

    def fake():
        calls.append(True)
        return answers[len(calls) - 1](calls)

    monkeypatch.setattr(update_check, "_check", fake)
    monkeypatch.setattr(update_check, "_result", None)
    monkeypatch.setattr(update_check, "_checked_at", 0.0)
    monkeypatch.delenv(update_check.OFF_SWITCH, raising=False)
    return calls


def test_checking_again_asks_at_most_once_a_minute_and_a_failure_keeps_the_update(monkeypatch):
    found = {"state": "update_available", "version": VERSION}

    def first(calls):
        update_check._asset = {"version": VERSION}
        return dict(found)

    def offline(calls):
        update_check._asset = None
        return {"state": "unavailable"}

    calls = release_answer(monkeypatch, [first, offline])
    monkeypatch.setattr(update_check, "_asset", None)
    now = [1000.0]
    monkeypatch.setattr(update_check.time, "monotonic", lambda: now[0])
    assert update_check.check_again() == found
    now[0] += 59
    assert update_check.check_again() == found and len(calls) == 1
    now[0] += 2
    assert update_check.check_again() == found and len(calls) == 2
    assert update_check.checked_asset() == {"version": VERSION}


def test_the_release_summary_is_a_few_plain_text_points():
    body = "# Title\n\n- **Snow** on [holidays](https://example.com)\n* `code` <b>x</b>\nprose\n" + "- more\n" * 9
    lines = update_check._summary(body)
    assert lines[:2] == ["Snow on holidays", "code <b>x</b>"] and len(lines) == update_check.SUMMARY_LINES
    assert update_check._summary(None) == []


@pytest.mark.parametrize("setup, ending", [(True, "-setup.exe"), (False, ".zip")])
def test_each_kind_of_copy_is_offered_its_own_file(setup, ending):
    def asset(end):
        name = TOP + end
        return {"name": name, "state": "uploaded", "size": 2_000_000, "digest": "sha256:" + "a" * 64,
                "browser_download_url": f"{update_check.DOWNLOAD_BASE}v{VERSION}/{name}"}

    release = {"assets": [asset(".zip"), asset("-setup.exe")]}
    chosen = update_check.platform_asset(release, VERSION, update_check.WINDOWS, setup=setup)
    assert chosen["name"] == TOP + ending
    assert update_check.platform_asset(release, VERSION, update_check.MACOS, setup=True) is None


def test_old_setup_downloads_are_cleaned_up_too(tmp_path):
    (tmp_path / "MySQL-DBA-Validator-v0.0.1-windows-x64-setup.exe").write_bytes(b"MZ")
    (tmp_path / "notes.txt").write_text("mine")
    update_download.remove_installed_downloads(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["notes.txt"]


def test_the_launcher_accepts_after_update_and_waits_for_the_old_copy(monkeypatch):
    """A permanent contract: every later version must accept the flag an older one passes."""
    assert launcher.AFTER_UPDATE_FLAG == "--after-update"
    source = inspect.getsource(launcher.run_windowed)
    assert source.index("wait_for_port_free(BACKEND_PORT") < source.index("if port_in_use(BACKEND_PORT)")
    busy = [True, True, False]
    monkeypatch.setattr(launcher, "port_in_use", lambda port: busy.pop(0))
    monkeypatch.setattr(launcher.time, "sleep", lambda seconds: None)
    launcher.wait_for_port_free(8420, 30)
    assert busy == []


def test_what_the_backend_starts_outlives_the_launchers_job():
    assert "0x2000 | 0x1000" in inspect.getsource(launcher.kill_with_parent)
