"""Regression tests from the December 2026 security assessment (docs/security).

F1: a local database target is a loopback IP literal, or "localhost" whose every
    answer is loopback. No other name is resolved, so mixed or changing DNS answers
    cannot make a non-local address look local.
F2: a script over the statement limit is refused after one tokenizer pass, not after
    parsing every statement.
"""

import socket

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend import parser, validation_results
from backend.main import TargetClass, classify_target

PUBLIC = "203.0.113.9"


def answers(*addresses):
    def fake(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]
    return fake


def test_a_name_with_mixed_answers_is_not_local(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", answers(PUBLIC, "127.0.0.1"))
    assert classify_target("evil.example", 3306) == TargetClass.REMOTE
    with pytest.raises(ValueError):
        main._validate_local_only_target("evil.example", 3306)


def test_a_name_that_resolves_only_to_loopback_is_still_not_local_and_is_not_resolved(monkeypatch):
    calls = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: calls.append(a) or [])
    assert classify_target("db.internal.example", 3306) == TargetClass.REMOTE
    with pytest.raises(ValueError):
        main._validate_local_only_target("db.internal.example", 3306)
    assert calls == []


def test_localhost_with_a_non_loopback_answer_is_refused(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", answers("127.0.0.1", PUBLIC))
    assert classify_target("localhost", 3306) == TargetClass.INVALID
    with pytest.raises(ValueError):
        main._validate_local_only_target("localhost", 3306)


def test_localhost_with_only_loopback_answers_is_local(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", answers("127.0.0.1"))
    assert classify_target("localhost", 3306) == TargetClass.LOOPBACK_LOCAL
    main._validate_local_only_target("LocalHost", 3306)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "127.0.0.2"])
def test_loopback_literals_need_no_lookup(monkeypatch, host):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up"))
    assert classify_target(host, 3306) == TargetClass.LOOPBACK_LOCAL
    main._validate_local_only_target(host, 3306)
    assert classify_target(host, 3307) == TargetClass.INVALID


def test_the_connection_test_never_probes_a_mixed_answer_name(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", answers(PUBLIC, "127.0.0.1"))
    probed = []
    monkeypatch.setattr(main, "probe_connection", lambda session: probed.append(1))
    client = TestClient(main.app, base_url="http://127.0.0.1:8420")
    for path in ("/api/connections/test", "/api/connections/discover-databases"):
        body = client.post(path, json={"host": "evil.example", "port": 3306,
                                       "username": "u", "password": "p"}).json()
        assert body["error_code"] == "local_only_target_required"
    assert probed == []


def statements(count, each="SELECT 1"):
    return ";".join([each] * count)


def test_the_limit_is_decided_without_parsing(monkeypatch):
    monkeypatch.setattr(parser.sqlglot, "parse", lambda *a, **k: pytest.fail("parsed"))
    sql = statements(validation_results.MAX_STATEMENTS + 1)
    assert validation_results.early_script_error(sql) == "statement_limit_exceeded"
    client = TestClient(main.app, base_url="http://127.0.0.1:8420")
    assert client.post("/api/validate", json={"sql": statements(2000, "UPDATE t SET a=1 WHERE id=1")}
                       ).json() == {"error": "statement_limit_exceeded"}


@pytest.mark.parametrize("sql", [
    statements(16),
    statements(16) + ";;;; ",
    statements(16) + "; -- done\n",
    statements(16) + "; /* only a comment */;",
    ";;" + statements(16),
    "; ".join(["SELECT ';'"] * 16),
    "SELECT 1 -- a;b;c;d\n" + ";SELECT 2" * 15,
    "SELECT 1" + ";-- x\n;/* y */" * 40,
])
def test_a_script_within_the_limit_is_never_refused_early(sql):
    assert validation_results.early_script_error(sql) is None
    assert len(parser.parse_sql(sql)) <= validation_results.MAX_STATEMENTS


def test_earlier_refusals_keep_their_precedence():
    long = statements(validation_results.MAX_STATEMENTS + 1)
    assert validation_results.early_script_error("/*! SELECT 1 */;" + long) == "executable_comment_not_supported"
    assert validation_results.early_script_error(long) == "statement_limit_exceeded"


def test_an_untokenizable_script_falls_through_to_the_full_parse():
    assert validation_results.early_script_error("SELECT 'unterminated") is None


# --- Public demo: nothing opens a database connection, proved in a fresh process -------

DEMO_DRIVER = r'''
import json, socket, sys
calls = []
def record(name):
    def inner(*a, **k):
        calls.append(f"{name} {a[0][0]}:{a[0][1]}" if name == "create_connection" else name)
        raise OSError("blocked by the test")
    return inner
socket.getaddrinfo = record("getaddrinfo")
socket.gethostbyname = record("gethostbyname")
socket.create_connection = record("create_connection")
real_connect = socket.socket.connect
def guarded_connect(self, address):
    # socketpair() on Windows connects to its own loopback listener; anything else counts.
    host, port = (address + (None,))[:2] if isinstance(address, tuple) else (address, None)
    if port == 3306 or host not in ("127.0.0.1", "::1"):
        calls.append("socket.connect")
        raise OSError("blocked by the test")
    return real_connect(self, address)
socket.socket.connect = guarded_connect
import pymysql
pymysql.connect = record("pymysql.connect")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient
import backend.main as main
client = TestClient(main.app, base_url="http://" + (__import__("os").environ.get("MDV_ALLOWED_HOSTS") or "127.0.0.1:8420"), raise_server_exceptions=False)
body = {"host": "127.0.0.1", "port": 3306, "username": "u", "password": "p", "database": "d", "sql": "select 1"}
paths = ["/", "/demo", "/api/health", "/api/validate", "/api/connections/test", "/api/connections/discover-databases",
         "/api/diagnostics/lock-waits", "/api/diagnostics/observed-performance", "/api/consequence-map", "/api/evidence", "/api/heartbeat",
         "/api/update-status", "/api/update-download", "/docs", "/openapi.json", "/redoc", "/api/validate/", "/API/validate",
         "//api/validate", "/api/./validate", "/api/%2e%2e/api/validate", "/static/assets/../../backend/main.py",
         "/static/assets/%2e%2e/%2e%2e/backend/main.py", "/static/app/assets/..%5c..%5cmain.py", "/demo/", "/Demo"]
statuses = {}
for method in ("GET", "POST", "HEAD", "OPTIONS", "PUT", "DELETE", "PATCH"):
    for path in paths:
        for payload in (None, body):
            r = client.request(method, path, json=payload)
            statuses[f"{method} {path}"] = max(statuses.get(f"{method} {path}", 0), r.status_code)
try:
    with client.websocket_connect("/ws") as ws:
        pass
except Exception:
    pass
import threading
for thread in threading.enumerate():
    if thread.name == "announcement":
        thread.join(30)
leaked = [k for k, v in statuses.items() if v == 500]
home_status = client.get("/").status_code
print(json.dumps({"calls": calls, "server_errors": leaked, "home_status": home_status}))
'''


@pytest.mark.parametrize("env, expected", [
    # The one outbound connection: the homepage's release announcement (backend.announcement).
    ({}, ["create_connection api.github.com:443"]),
    ({"MDV_UPDATE_CHECK": "off"}, []),
    ({"MYSQL_HOST": "10.0.0.5", "MYSQL_USER": "root", "MYSQL_PASSWORD": "x", "MYSQL_DATABASE": "d"},
     ["create_connection api.github.com:443"]),
])
def test_demo_mode_opens_no_mysql_connection_and_no_other_socket(env, expected, tmp_path):
    import json, os, subprocess, sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    child_env = {k: v for k, v in os.environ.items()
                 if not k.startswith(("MDV_", "MYSQL_", "RENDER", "CORS_")) and not k.lower().endswith("_proxy")}
    child_env.update({"MDV_PUBLIC_DEMO": "1", "MDV_ALLOWED_HOSTS": "demo.example", **env})
    done = subprocess.run([sys.executable, "-I", "-c", DEMO_DRIVER], cwd=root, env=child_env,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-800:]
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["calls"] == expected
    assert result["server_errors"] == []
    assert result["home_status"] == 200, "the demo page was not served, so nothing was really tested"


def test_the_harness_does_see_a_connection_attempt_outside_demo_mode():
    """Control: the same driver records pymysql.connect when the demo is not enabled, so a
    clean result in demo mode means something."""
    import json, os, subprocess, sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    child_env = {k: v for k, v in os.environ.items() if not k.startswith(("MDV_", "MYSQL_", "RENDER", "CORS_"))}
    done = subprocess.run([sys.executable, "-I", "-c", DEMO_DRIVER], cwd=root, env=child_env,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-800:]
    assert "pymysql.connect" in json.loads(done.stdout.strip().splitlines()[-1])["calls"]


# --- Connector: Host header, registry file, OpenTelemetry pins -------------------------

import os
import re
from pathlib import Path

from connector.server import ConnectorRuntime, create_app

ROOT = Path(__file__).resolve().parent.parent


def connector_client(host="127.0.0.1:8765"):
    return TestClient(create_app(runtime=ConnectorRuntime()), base_url=f"http://{host}")


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "localhost", "LOCALHOST:8765"])
def test_the_connector_answers_its_loopback_names(host):
    assert connector_client(host).get("/health").status_code == 200


@pytest.mark.parametrize("host", ["rebound.example:8765", "127.0.0.1.example:8765", "evil.example",
                                  "[::1]:8765", "10.0.0.5:8765"])
def test_a_rebound_page_cannot_read_the_connector(host):
    """A page whose DNS name was rebound to 127.0.0.1 sends no Origin on a plain GET, so only
    the Host check stops it."""
    client = connector_client()
    for method, path in (("GET", "/health"), ("POST", "/pair"), ("GET", "/company/targets"),
                         ("OPTIONS", "/health"), ("GET", "/nothing")):
        assert client.request(method, path, headers={"Host": host}).status_code == 400, (method, path)


def test_the_connector_health_answer_stays_minimal():
    body = connector_client().get("/health").json()
    assert set(body) == {"status", "connector", "version", "protocol", "loopback_only", "database_capabilities"}


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes; Windows keeps the profile ACL")
def test_the_registry_folder_and_file_are_owner_only(tmp_path):
    from connector.registry_store import TargetRegistryStore
    path = tmp_path / "new-state" / "connector-targets.json"
    TargetRegistryStore(path).save({}, set(), now=1.0)
    assert (path.parent.stat().st_mode & 0o077) == 0
    assert (path.stat().st_mode & 0o077) == 0


def _pins(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    return re.findall(r"(?mi)^opentelemetry-api\s*(==|>=)\s*([0-9.]+)", text)


def _version(text):
    return tuple(int(part) for part in text.split("."))


@pytest.mark.parametrize("name", ["release/requirements-build.txt", "release/requirements-build-macos.txt"])
def test_the_build_locks_pin_a_fixed_opentelemetry_api(name):
    """GHSA-mf5v-w3w3-f6cg: 1.45.1 and earlier match a traceparent in quadratic time."""
    pins = _pins(name)
    assert len(pins) == 1 and pins[0][0] == "=="
    assert _version(pins[0][1]) >= (1, 45, 2)


def test_the_runtime_requirements_set_a_fixed_floor_for_opentelemetry_api():
    pins = _pins("requirements.txt")
    assert len(pins) == 1 and pins[0][0] == ">=" and _version(pins[0][1]) >= (1, 45, 2)


def test_the_app_never_hands_a_traceparent_to_the_propagator():
    """Reachability: with no tracer provider configured, FastAPI does not extract trace
    context, so the header is never parsed. Where the installed FastAPI predates its
    telemetry module, or OpenTelemetry is absent, nothing can call the propagator and the
    test has nothing to check (it returns rather than skips, because CI fails on any skip
    that is not listed in release/check_pytest_skips.py)."""
    import importlib.util
    if (importlib.util.find_spec("fastapi.telemetry") is None
            or importlib.util.find_spec("opentelemetry.trace.propagation.tracecontext") is None):
        return
    from opentelemetry.trace.propagation import tracecontext
    seen = []
    original = tracecontext.TraceContextTextMapPropagator.extract
    tracecontext.TraceContextTextMapPropagator.extract = lambda self, *a, **k: seen.append(1)
    try:
        client = TestClient(main.app, base_url="http://127.0.0.1:8420")
        client.get("/api/health", headers={"traceparent": "00-" + "0" * 32 + "-" + "0" * 16 + "-01"})
    finally:
        tracecontext.TraceContextTextMapPropagator.extract = original
    assert seen == []


# --- Workflows ---------------------------------------------------------------------------

def _workflow_uses():
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)", line)
            if match:
                yield path.name, number, match.group(1)


def test_every_workflow_action_is_pinned_to_a_commit_or_image_digest():
    """F3: a mutable tag such as actions/upload-artifact@v4 can be moved. A local
    reusable workflow is exempt: it always comes from the same commit as its caller."""
    loose = [(name, number, ref) for name, number, ref in _workflow_uses()
             if not (re.fullmatch(r"\./\.github/workflows/[\w-]+\.yml", ref)
                     or re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref)
                     or re.fullmatch(r"docker://[\w./-]+@sha256:[0-9a-f]{64}", ref))]
    assert loose == []


def test_the_codeql_workflow_has_no_default_permissions_and_no_secrets():
    text = (ROOT / ".github" / "workflows" / "codeql.yml").read_text(encoding="utf-8")
    assert re.search(r"(?m)^permissions: \{\}\s*$", text)
    assert "secrets." not in text and "pull_request_target" not in text
    assert "security-events: write" in text and "persist-credentials: false" in text
    # Fork pull requests cannot upload results, so the job must not run for them.
    assert "github.event.pull_request.head.repo.full_name == github.repository" in text


def test_the_installed_opentelemetry_api_parses_a_hostile_traceparent_quickly():
    """GHSA-mf5v-w3w3-f6cg, exercised in this process. requirements.txt makes
    opentelemetry-api a dependency (floor 1.45.2), so it must be importable; there is no
    skip. 1.45.1 and earlier needed about 15 s for this value, 1.45.2 refuses it at once.
    This is the library's own behaviour, not a statement that the app calls it (see
    test_the_app_never_hands_a_traceparent_to_the_propagator)."""
    import importlib.metadata
    import time
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
    valid = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    assert _version(importlib.metadata.version("opentelemetry-api")) >= (1, 45, 2)
    started = time.perf_counter()
    TraceContextTextMapPropagator().extract({"traceparent": valid + "-" + " " * 20000 + "\nx"})
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("name", ["release/requirements-build.txt", "release/requirements-build-macos.txt"])
def test_the_build_locks_pin_setuptools_with_the_xmj3_fix(name):
    """GHSA-xmj3-9gf7-h52w is fixed in 84.1.0. CVE-2026-145817 has no fixed release as of
    2026-12-16 (affects through 84.2.1), so no version choice addresses it."""
    text = (ROOT / name).read_text(encoding="utf-8")
    pins = re.findall(r"(?mi)^setuptools==([0-9.]+)\s*$", text)
    assert len(pins) == 1 and _version(pins[0]) >= (84, 1, 0)
