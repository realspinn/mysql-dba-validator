"""The company connector inside the desktop engine (release/desktop_connector.py)."""

import socket
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from connector import server
from connector.registry_store import default_registry_path, lock_registry
from release.desktop_connector import DesktopConnector

ORIGIN = "http://127.0.0.1:5999"
ADD = {"display_name": "Reporting", "host": "db.example.test", "port": 3306, "trust": "system"}


@pytest.fixture(autouse=True)
def fake_dns_and_trust(monkeypatch):
    monkeypatch.setattr(server.socket, "getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", 0))])
    monkeypatch.setattr(server, "_system_trust_context", lambda: None)


class Box:
    """Stands for the native confirmation box."""

    def __init__(self, answer=True, gate=None):
        self.answer, self.gate, self.shown = answer, gate, []

    def __call__(self, title, text):
        self.shown.append(title + "\n" + text)
        if self.gate:
            assert self.gate.wait(10)
        return self.answer


@pytest.fixture
def make(tmp_path):
    made = []

    def build(box=None, **environ):
        environ = {"LOCALAPPDATA": str(tmp_path), **environ}
        web = FastAPI()

        @web.get("/api/health")
        def health():
            return {"status": "ok"}

        app = DesktopConnector(web, origin=ORIGIN, environ=environ, confirm=box or Box())
        made.append(app)
        client = TestClient(app, base_url=ORIGIN)
        client.__enter__()  # one event loop for all requests
        made.append(client)
        return app, client

    yield build
    for item in reversed(made):
        item.close() if isinstance(item, DesktopConnector) else item.__exit__(None, None, None)


def post(client, path, body=None, token=None, origin=ORIGIN):
    headers = {"Origin": origin} if origin else {}
    if token:
        headers["Authorization"] = "Bearer " + token
    return client.post("/api/connector" + path, json=body or {}, headers=headers)


def session(client):
    return post(client, "/desktop/session").json()["session_token"]


def decided(client, token, request_id):
    for _ in range(200):
        answer = post(client, "/desktop/decision", {"request_id": request_id}, token).json()
        if answer["status"] != "awaiting_approval":
            return answer
        time.sleep(0.02)
    raise AssertionError("no decision")


def targets(client, token):
    return post(client, "/desktop/targets", token=token).json()["targets"]


def test_an_approved_box_adds_the_target_and_it_survives_a_restart(make):
    box = Box()
    app, client = make(box)
    token = session(client)
    request_id = post(client, "/desktop/add", ADD, token).json()["request_id"]
    assert decided(client, token, request_id)["status"] == "approved"
    assert "db.example.test" in box.shown[0] and "10.20.30.40" in box.shown[0] and "Code" not in box.shown[0]
    app.close()
    _, again = make()
    assert [t["host"] for t in targets(again, session(again))] == ["db.example.test"]


def test_declining_adds_nothing_and_repeated_declines_stop_the_boxes(make):
    box = Box(answer=False)
    _, client = make(box)
    token = session(client)
    for _ in range(server.APPROVAL_RATE_LIMIT_MAX_FAILURES):
        request_id = post(client, "/desktop/add", ADD, token).json()["request_id"]
        assert decided(client, token, request_id)["status"] == "declined"
    assert post(client, "/desktop/add", ADD, token).json()["error_code"] == "approval_rate_limited"
    assert targets(client, token) == [] and len(box.shown) == server.APPROVAL_RATE_LIMIT_MAX_FAILURES


def test_one_box_at_a_time_and_the_engine_answers_while_it_is_open(make):
    gate = threading.Event()
    _, client = make(Box(gate=gate))
    token = session(client)
    request_id = post(client, "/desktop/add", ADD, token).json()["request_id"]
    assert client.get("/api/health").status_code == 200
    second = post(client, "/desktop/add", dict(ADD, host="other.example.test"), token)
    assert second.json()["error_code"] == "confirmation_already_open"
    gate.set()
    assert decided(client, token, request_id)["status"] == "approved"


def test_an_expired_request_is_not_approved_by_a_late_click(make, monkeypatch):
    gate = threading.Event()
    app, client = make(Box(gate=gate))
    token = session(client)
    request_id = post(client, "/desktop/add", ADD, token).json()["request_id"]
    app.runtime.target_requests[request_id].expires_at = 0
    gate.set()
    assert decided(client, token, request_id)["error_code"] == "target_request_not_found"
    assert targets(client, token) == []


def test_removing_needs_the_box(make):
    box = Box()
    _, client = make(box)
    token = session(client)
    decided(client, token, post(client, "/desktop/add", ADD, token).json()["request_id"])
    target_id = targets(client, token)[0]["target_id"]
    box.answer = False
    decided(client, token, post(client, "/desktop/remove", {"target_id": target_id}, token).json()["request_id"])
    assert len(targets(client, token)) == 1
    box.answer = True
    decided(client, token, post(client, "/desktop/remove", {"target_id": target_id}, token).json()["request_id"])
    assert targets(client, token) == []


@pytest.mark.parametrize("path", ["/pair", "/company/target-requests", "/company/target-requests/confirm"])
def test_the_consoles_code_routes_do_not_exist_here(make, path):
    _, client = make()
    assert post(client, path, token=session(client)).status_code == 404


def test_the_session_is_browser_scoped_and_only_one_at_a_time(make):
    app, client = make()
    first = session(client)
    second = session(client)
    assert app.runtime.session_scope(second) == server.SESSION_SCOPE_BROWSER
    assert post(client, "/desktop/targets", token=first).status_code == 401
    # Operator routes stay closed to the page.
    assert post(client, "/company/targets", ADD, second).json()["error_code"] == "insufficient_session_scope"


@pytest.mark.parametrize("origin", [None, "http://evil.example", "http://127.0.0.1:8420"])
def test_only_the_engines_own_origin_gets_in(make, origin):
    _, client = make()
    assert post(client, "/desktop/session", origin=origin).status_code == 401


def test_a_foreign_host_is_refused_by_the_connector(make):
    _, client = make()
    token = session(client)
    answer = client.post("/api/connector/unpair", headers={"Host": "evil.example", "Origin": ORIGIN,
                                                           "Authorization": "Bearer " + token})
    assert answer.status_code == 400


def test_connector_routes_run_and_are_not_cached(make):
    _, client = make()
    token = session(client)
    answer = post(client, "/company/targets/nope/databases", {"username": "u", "password": "p"}, token)
    assert answer.status_code == 404 and answer.headers["cache-control"] == "no-store"


def test_a_registry_in_use_disables_only_the_connector(make, tmp_path):
    held = lock_registry(default_registry_path({"LOCALAPPDATA": str(tmp_path)}))
    try:
        _, client = make()
        assert post(client, "/desktop/session").json()["error_code"] == "connector_in_use"
        assert client.get("/api/health").status_code == 200
    finally:
        held.close()


def test_a_corrupt_registry_is_left_as_it_is(make, tmp_path):
    path = default_registry_path({"LOCALAPPDATA": str(tmp_path)})
    path.parent.mkdir(parents=True)
    path.write_text("not json")
    _, client = make()
    assert post(client, "/desktop/session").json()["error_code"] == "target_registry_unavailable"
    assert path.read_text() == "not json"


def test_a_bad_ca_setting_disables_only_the_connector(make, tmp_path):
    _, client = make(CONNECTOR_TLS_CA=str(tmp_path / "missing.pem"))
    assert post(client, "/desktop/session").json()["error_code"] == "tls_ca_invalid"


def test_an_oversized_body_is_refused(make):
    _, client = make()
    answer = client.post("/api/connector/desktop/add", content=b"x" * (server.MAX_TARGET_REQUEST_PAYLOAD_BYTES + 1),
                         headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    assert answer.status_code == 413


def test_closing_while_a_box_is_open_keeps_the_saved_connections(make, tmp_path):
    box = Box()
    app, client = make(box)
    token = session(client)
    decided(client, token, post(client, "/desktop/add", ADD, token).json()["request_id"])
    path = default_registry_path({"LOCALAPPDATA": str(tmp_path)})
    saved = path.read_bytes()
    box.gate = threading.Event()
    post(client, "/desktop/add", dict(ADD, host="other.example.test"), token)
    runtime = app.runtime
    request = next(iter(runtime.target_requests.values()))
    app.close()
    # The click arrives after the engine began to stop.
    with pytest.raises(server.CompanyTargetOperationError):
        runtime.confirm_target_request(token, request.request_id, request.code)
    box.gate.set()
    time.sleep(0.2)
    assert path.read_bytes() == saved


def test_a_long_host_name_is_shown_to_its_end(make):
    box = Box(answer=False)
    _, client = make(box)
    token = session(client)
    host = "db1.corp.example.test." + ".".join(["a" * 60] * 3) + ".attacker.test"
    decided(client, token, post(client, "/desktop/add", dict(ADD, host=host), token).json()["request_id"])
    assert host in box.shown[0].replace("\n    ", "")


def test_reapproval_shows_the_addresses_approved_before(make, monkeypatch):
    box = Box()
    _, client = make(box)
    token = session(client)
    decided(client, token, post(client, "/desktop/add", ADD, token).json()["request_id"])
    target_id = targets(client, token)[0]["target_id"]
    monkeypatch.setattr(server.socket, "getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.99.99.99", 0))])
    decided(client, token, post(client, "/desktop/add", {"target_id": target_id}, token).json()["request_id"])
    assert "10.99.99.99" in box.shown[-1] and "Approved before:\n    10.20.30.40" in box.shown[-1]
