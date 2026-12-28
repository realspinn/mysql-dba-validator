"""The backend the Windows desktop window runs (release/desktop_backend.py).

Verification level: the guard over TestClient, the socket and launcher logic directly.
The window itself (desktop/, Rust) has its own unit tests, run by the Windows build,
and is driven end to end by release/smoke_test_artifact.py.
"""

from __future__ import annotations

import socket

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from connector.server import normalize_allowed_origin
from release import desktop_backend, launcher

TOKEN = "a1" * 32


def guarded() -> TestClient:
    return TestClient(desktop_backend.TokenGuard(app, TOKEN), base_url="http://127.0.0.1:50000")


@pytest.mark.parametrize("headers", [{}, {"x-mdv-token": "b2" * 32}, {"x-mdv-token": TOKEN[:-1]},
                                     [("x-mdv-token", TOKEN), ("x-mdv-token", TOKEN)]])
@pytest.mark.parametrize("path", ["/", "/api/health", "/static/assets/favicon.svg", "/docs"])
def test_nothing_is_served_without_this_runs_token(path, headers):
    response = guarded().get(path, headers=headers)
    assert (response.status_code, response.text) == (401, "Unauthorized")


def test_with_the_token_the_application_answers_as_usual():
    client = guarded()
    headers = {"x-mdv-token": TOKEN}
    assert client.get("/api/health", headers=headers).status_code == 200
    answer = client.post("/api/validate", json={"sql": "DELETE FROM users"}, headers=headers)
    assert answer.json()["overall_risk_level"] in {"HIGH", "CRITICAL"}
    # The window rewrites its page's Origin to the backend's own; another stays refused.
    own = {**headers, "origin": "http://127.0.0.1:50000"}
    assert client.post("/api/heartbeat", headers=own).status_code == 204
    foreign = {**headers, "origin": "http://evil.example"}
    assert client.post("/api/heartbeat", headers=foreign).status_code == 403


@pytest.mark.parametrize("token", ["", "short"])
def test_the_desktop_backend_never_serves_without_a_token(token, tmp_path):
    assert desktop_backend.run(token, tmp_path) == 2
    assert not (tmp_path / "logs").exists()


def test_the_port_is_on_loopback_only_and_is_picked_by_the_system():
    with desktop_backend.listening_socket() as sock:
        host, port = sock.getsockname()
        assert host == "127.0.0.1" and port > 0
        other = socket.socket()
        with other, pytest.raises(OSError):
            other.bind(("127.0.0.1", port))


def test_the_launcher_takes_the_token_out_of_the_environment(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setenv(desktop_backend.TOKEN_ENV, TOKEN)
    monkeypatch.setattr(launcher, "data_dir", lambda environ=None: tmp_path)
    monkeypatch.setattr(launcher, "isolate_dotenv", lambda path: False)
    monkeypatch.setattr(desktop_backend, "run", lambda token, data, private: seen.update(
        token=token, inherited=desktop_backend.TOKEN_ENV in __import__("os").environ) or 0)
    assert launcher.main([desktop_backend.FLAG]) == 0
    assert seen == {"token": TOKEN, "inherited": False}


def test_the_token_is_never_passed_to_another_backend(monkeypatch):
    monkeypatch.setenv(desktop_backend.TOKEN_ENV, TOKEN)
    assert desktop_backend.TOKEN_ENV not in launcher.backend_command()[1]


def test_the_connector_allows_exactly_the_desktop_windows_origin():
    assert normalize_allowed_origin(launcher.DESKTOP_ORIGIN) == "http://mdv.localhost"
    assert launcher.DESKTOP_ORIGIN in launcher.DEFAULT_PAGE_ORIGINS
    for other in ("http://evil.localhost", "http://mdv.localhost:8000", "http://mdv.localhost.example",
                  "http://a.mdv.localhost"):
        with pytest.raises(ValueError):
            normalize_allowed_origin(other)
