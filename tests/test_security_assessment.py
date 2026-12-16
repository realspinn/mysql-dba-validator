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
        calls.append(name)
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
         "/api/diagnostics/lock-waits", "/api/diagnostics/observed-performance", "/api/evidence", "/api/heartbeat",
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
leaked = [k for k, v in statuses.items() if v == 500]
print(json.dumps({"calls": calls, "server_errors": leaked}))
'''


@pytest.mark.parametrize("env", [
    {"MDV_PUBLIC_DEMO": "1", "MDV_ALLOWED_HOSTS": "demo.example"},
    {"MDV_PUBLIC_DEMO": "1", "MDV_ALLOWED_HOSTS": "demo.example", "MYSQL_HOST": "10.0.0.5",
     "MYSQL_USER": "root", "MYSQL_PASSWORD": "x", "MYSQL_DATABASE": "d"},
])
def test_demo_mode_opens_no_lookup_socket_or_mysql_connection(env, tmp_path):
    import json, os, subprocess, sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    child_env = {k: v for k, v in os.environ.items()
                 if not k.startswith(("MDV_", "MYSQL_", "RENDER", "CORS_"))}
    child_env.update(env)
    done = subprocess.run([sys.executable, "-I", "-c", DEMO_DRIVER], cwd=root, env=child_env,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-800:]
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["calls"] == []
    assert result["server_errors"] == []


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
