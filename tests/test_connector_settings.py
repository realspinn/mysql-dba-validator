"""Saved company connections in the desktop application: settings, saved logins and the
connection test (release/company_profiles.py, release/desktop_connector.py).

The connection test runs against a small TLS MySQL server on this machine that records
every packet after sign-in, so "no SQL is sent" is checked on the wire.
"""

from __future__ import annotations

import datetime
import json
import os
import socket
import ssl
import struct
import threading
import time
import uuid

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.testclient import TestClient

from connector import server
from connector.registry_store import RegistryPersistenceError
from release.company_profiles import (
    CredentialStoreError,
    UnavailableCredentialStore,
    WindowsCredentialStore,
    credential_name,
    encode_entry,
)
from release.desktop_connector import DesktopConnector

ORIGIN = "http://127.0.0.1:5999"
HOST = "db.example.test"
PASSWORD = "s3cret-pass-DoNotLeak"
ADD = {"display_name": "Reporting", "host": HOST, "port": 3306, "trust": "system"}


@pytest.fixture(autouse=True)
def fake_dns_and_trust(monkeypatch):
    real = socket.getaddrinfo
    monkeypatch.setattr(server.socket, "getaddrinfo", lambda host, *a, **k: (
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", 0))]
        if str(host).endswith(".example.test") else real(host, *a, **k)))
    monkeypatch.setattr(server, "_system_trust_context", ssl.create_default_context)


class Vault:
    available = True

    def __init__(self):
        self.entries: dict[str, dict] = {}
        self.fail_delete = False

    def get(self, name):
        entry = self.entries.get(name)
        return dict(entry) if entry else None

    def set(self, name, entry):
        encode_entry(entry)
        self.entries[name] = dict(entry)

    def delete(self, name):
        if self.fail_delete:
            raise CredentialStoreError("secure_store_delete_failed")
        self.entries.pop(name, None)


class Box:
    def __init__(self):
        self.answer, self.shown = True, []

    def __call__(self, title, text):
        self.shown.append(title + "\n" + text)
        return self.answer


class App:
    def __init__(self, tmp_path, vault, box, **environ):
        self.vault, self.box, self.data = vault, box, tmp_path / "MySQLDBAValidator"
        self.desktop = DesktopConnector(FastAPI(), origin=ORIGIN, confirm=box, credentials=vault,
                                        environ={"LOCALAPPDATA": str(tmp_path), **environ})
        self.client = TestClient(self.desktop, base_url=ORIGIN)
        self.client.__enter__()
        self.token = self.post("/desktop/session", token=None).json()["session_token"]

    def post(self, path, body=None, token="", origin=ORIGIN):
        headers = {"Origin": origin}
        if token != None:  # noqa: E711 - "" means the paired session
            headers["Authorization"] = "Bearer " + (token or self.token)
        return self.client.post("/api/connector" + path, json=body or {}, headers=headers)

    def decide(self, path, body):
        asked = self.post(path, body)
        assert asked.status_code == 200, asked.text
        for _ in range(300):
            answer = self.post("/desktop/decision", {"request_id": asked.json()["request_id"]}).json()
            if answer["status"] != "awaiting_approval":
                return answer
            time.sleep(0.02)
        raise AssertionError("no decision")

    def add(self, **changes) -> str:
        return self.decide("/desktop/add", {**ADD, **changes})["target_id"]

    def connections(self) -> dict:
        return {row["target_id"]: row for row in self.post("/desktop/connections").json()["connections"]}

    def save_login(self, target_id, username="analyst", password=PASSWORD):
        return self.post("/desktop/credential",
                         {"target_id": target_id, "username": username, "password": password})

    def profile(self, target_id, **changes):
        row = self.connections()[target_id]
        body = {key: row[key] for key in
                ("target_id", "display_name", "environment", "username", "database", "connect_timeout")}
        return self.post("/desktop/profile", {**body, **changes})

    def close(self):
        self.client.__exit__(None, None, None)
        self.desktop.close()


@pytest.fixture
def make(tmp_path):
    made = []

    def build(vault=None, box=None, **environ):
        app = App(tmp_path, Vault() if vault is None else vault, box or Box(), **environ)
        made.append(app)
        return app

    yield build
    for app in made:
        app.close()


def files(app) -> str:
    return "".join(path.read_text(encoding="utf-8", errors="replace")
                   for path in app.data.rglob("*") if path.is_file() and path.suffix != ".lock")


# ---------------------------------------------------------------- settings and saved logins

def test_one_connection_at_a_time_is_the_default(make):
    vault = Vault()
    app = make(vault)
    first, second = app.add(), app.add(host="two.example.test")
    for chosen in (first, second):
        assert app.post("/desktop/default", {"target_id": chosen}).status_code == 200
    assert [row["default"] for row in (app.connections()[first], app.connections()[second])] == [False, True]
    assert app.post("/desktop/default", {"target_id": "ui-unknown"}).status_code == 404
    assert app.post("/desktop/default", {"target_id": ""}).status_code == 200
    assert not any(row["default"] for row in app.connections().values())


def test_settings_persist_across_a_restart_and_never_hold_a_password(make):
    vault = Vault()
    app = make(vault)
    target = app.add()
    assert app.profile(target, display_name="Reporting EU", environment="Production", username="analyst",
                       database="orders", connect_timeout=12).status_code == 200
    saved = app.save_login(target)
    assert saved.status_code == 200 and PASSWORD not in saved.text
    assert PASSWORD not in files(app)
    app.close()
    again = make(vault)
    row = again.connections()[target]
    assert (row["display_name"], row["environment"], row["username"], row["database"],
            row["connect_timeout"], row["saved_login"]) == (
        "Reporting EU", "Production", "analyst", "orders", 12, "saved")
    assert again.desktop.runtime.connect_timeouts[target] == 12
    listed = again.post("/desktop/connections")
    assert PASSWORD not in listed.text and "password" not in listed.text


@pytest.mark.parametrize("change", [
    {"environment": "Prod"}, {"connect_timeout": 2}, {"connect_timeout": 31}, {"connect_timeout": "5"},
    {"username": "a\nb"}, {"display_name": "x" * 65}, {"display_name": "a‮b"}, {"password": "x"},
])
def test_invalid_settings_are_refused_and_nothing_is_saved(make, change):
    app = make()
    target = app.add()
    before = app.connections()[target]
    assert app.profile(target, **change).status_code == 400
    assert app.connections()[target] == before


def test_a_saved_login_is_filled_in_only_for_the_page_and_the_approved_destination(make, monkeypatch):
    seen = {}

    def discover(self, target_id, *, username, password, session_token):
        seen.update(username=username, password=password)
        return {"status": "success", "target_id": target_id, "databases": ["orders"], "complete": True}

    monkeypatch.setattr(server.ConnectorRuntime, "discover_company_databases", discover)
    app = make()
    target = app.add()
    path = f"/company/targets/{target}/databases"
    assert app.post(path, {"saved_login": True}).json()["error_code"] == "saved_login_unavailable"
    app.save_login(target)
    answer = app.post(path, {"saved_login": True})
    assert answer.status_code == 200 and seen == {"username": "analyst", "password": PASSWORD}
    assert PASSWORD not in answer.text

    seen.clear()
    assert app.post(path, {"saved_login": True}, origin="http://evil.example").status_code == 401
    assert app.post(path, {"saved_login": True}, token="nope").status_code == 401
    assert app.post(path, {"saved_login": "yes"}).status_code == 400
    assert app.post(path, {"saved_login": True, "password": "other"}).status_code == 400
    assert app.post(f"/company/targets/{target}/connect", {"saved_login": True}).status_code == 400
    assert not seen


@pytest.mark.parametrize("field,value", [("host", "other.example.test"), ("port", 3307), ("tls_policy", "configured")])
def test_a_saved_login_is_never_sent_after_the_destination_or_trust_changed(make, field, value):
    app = make()
    target = app.add()
    app.save_login(target)
    next(iter(app.vault.entries.values()))[field] = value
    answer = app.post(f"/company/targets/{target}/databases", {"saved_login": True})
    assert answer.json()["error_code"] == "saved_login_unavailable"
    assert app.connections()[target]["saved_login"] == "unusable"


def test_a_revoked_connection_gets_no_saved_login(make):
    app = make()
    target = app.add()
    app.save_login(target)
    app.desktop.runtime.revoke_company_target(target)
    answer = app.post(f"/company/targets/{target}/databases", {"saved_login": True})
    assert answer.json()["error_code"] == "company_target_not_approved"


def test_changing_the_username_drops_the_password_saved_for_the_old_one(make):
    app = make()
    target = app.add()
    app.save_login(target)
    assert app.profile(target, username="someone-else").json()["login_dropped"] is True
    assert not app.vault.entries


def test_forgetting_and_removing_delete_the_saved_login(make):
    app = make()
    first, second = app.add(), app.add(host="two.example.test")
    app.save_login(first)
    app.save_login(second)
    assert app.post("/desktop/forget-credential", {"target_id": first}).status_code == 200
    assert app.connections()[first]["saved_login"] == "none"
    assert app.decide("/desktop/remove", {"target_id": second})["status"] == "approved"
    assert not app.vault.entries and second not in files(app).split('"targets"')[-1]


def test_a_login_that_cannot_be_deleted_keeps_the_connection_and_says_so(make):
    app = make()
    target = app.add()
    app.save_login(target)
    app.vault.fail_delete = True
    answer = app.decide("/desktop/remove", {"target_id": target})
    assert (answer["status"], answer["error_code"]) == ("failed", "secure_store_delete_failed")
    assert target in app.connections() and app.vault.entries


def test_no_login_is_saved_for_a_removed_connection(make):
    app = make()
    target = app.add()
    app.decide("/desktop/remove", {"target_id": target})
    assert app.save_login(target).status_code == 404
    assert not app.vault.entries


def test_a_login_saved_while_its_connection_is_being_removed_is_not_left_behind(make):
    deleting, carry_on = threading.Event(), threading.Event()

    class SlowVault(Vault):
        def delete(self, name):
            deleting.set()
            assert carry_on.wait(5)
            super().delete(name)

    app = make(SlowVault())
    target = app.add()
    asked = app.post("/desktop/remove", {"target_id": target})
    assert asked.status_code == 200 and deleting.wait(5)
    saved = []
    saving = threading.Thread(target=lambda: saved.append(app.save_login(target).status_code))
    saving.start()
    saving.join(0.3)
    assert saving.is_alive() and not app.vault.entries  # it waits for the removal
    carry_on.set()
    saving.join(5)
    assert saved == [404] and not app.vault.entries


def test_new_addresses_can_be_approved_without_losing_settings_or_login(make, monkeypatch):
    app = make()
    target = app.add()
    app.profile(target, environment="Production")
    app.save_login(target)
    monkeypatch.setattr(server.socket, "getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.41", 0))])
    answer = app.decide("/desktop/add", {"target_id": target})
    assert (answer["status"], answer["target_id"]) == ("approved", target)
    row = app.connections()[target]
    assert row["addresses"] == ["10.20.30.41"] and row["approval_state"] == "approved"
    assert (row["environment"], row["username"], row["saved_login"]) == ("Production", "analyst", "saved")
    assert "Approve the new addresses" in app.box.shown[-1]


def test_a_login_whose_settings_cannot_be_written_is_not_kept(make, monkeypatch):
    app = make()
    target = app.add()

    def refuse(*args, **kwargs):
        raise CredentialStoreError("profiles_unreadable")

    monkeypatch.setattr(app.desktop.profiles, "update", refuse)
    assert app.save_login(target).status_code >= 400
    assert not app.vault.entries


def test_a_saved_login_is_filled_in_without_growing_non_ascii_sql(make):
    app = make()
    target = app.add()
    app.save_login(target)
    sql = "SELECT '" + "\u00e9" * 1000 + "'"
    refused, sent = app.desktop._fill_saved_login(
        "POST", f"/company/targets/{target}/validate",
        {"origin": ORIGIN, "authorization": "Bearer " + app.token},
        json.dumps({"saved_login": True, "sql": sql}, ensure_ascii=False).encode("utf-8"))
    assert refused is None and sql.encode("utf-8") in sent and json.loads(sent)["password"] == PASSWORD


def test_a_result_for_a_login_changed_during_the_test_is_not_kept(make, monkeypatch):
    app = make()
    target = app.add()

    def probe(self, target_id, **login):
        app.save_login(target_id, username="other")
        return {"ok": True, "code": None, "tls_version": "TLSv1.3", "stages": []}

    monkeypatch.setattr(server.ConnectorRuntime, "probe_company_target", probe)
    answer = app.post("/desktop/test", {"target_id": target, "username": "analyst", "password": PASSWORD})
    assert answer.status_code == 200 and app.connections()[target]["last_test"] is None


def test_logins_left_by_a_console_removal_are_deleted_at_the_next_start(make):
    vault = Vault()
    app = make(vault)
    target = app.add()
    app.save_login(target)
    app.desktop.runtime.delete_company_target(target)  # as the Console's command does
    other = credential_name(app.data / "another.json", target)
    vault.entries[other] = {"username": "x"}
    app.close()
    make(vault)
    assert list(vault.entries) == [other]


def test_without_a_secure_store_nothing_is_saved(make):
    app = make(UnavailableCredentialStore())
    target = app.add()
    assert app.save_login(target).json()["error_code"] == "secure_store_unavailable"
    assert app.post("/desktop/connections").json()["secure_store"] is False


def test_an_unreadable_settings_file_is_left_alone(make, tmp_path):
    folder = tmp_path / "MySQLDBAValidator"
    folder.mkdir()
    (folder / "company-profiles.json").write_text("not json", encoding="utf-8")
    app = make()
    target = app.add()
    assert app.post("/desktop/connections").json()["settings_readable"] is False
    assert app.profile(target, environment="Test").json()["error_code"] == "profiles_unreadable"
    assert (folder / "company-profiles.json").read_text(encoding="utf-8") == "not json"


def test_an_oversized_login_is_refused_not_cut_short():
    with pytest.raises(CredentialStoreError, match="saved_login_too_long"):
        encode_entry({"username": "u" * 128, "password": "é" * 1300})


@pytest.mark.skipif(os.name != "nt", reason="Windows Credential Manager")
def test_windows_credential_manager_round_trip():
    store, name = WindowsCredentialStore(), "MySQLDBAValidator/test/" + uuid.uuid4().hex
    entry = {"username": "analyst", "password": "pässwörd-☃", "port": 3306, "tls_policy": None}
    try:
        assert store.get(name) is None
        store.set(name, entry)
        assert store.get(name) == entry
    finally:
        store.delete(name)
    assert store.get(name) is None
    store.delete(name)  # nothing there is not an error


# ---------------------------------------------------------------- changing the destination

def test_a_new_port_replaces_the_connection_after_the_box_and_drops_the_password(make):
    app = make()
    old = app.add()
    app.profile(old, environment="Staging", username="analyst")
    app.save_login(old)
    answer = app.decide("/desktop/edit", {**ADD, "target_id": old, "port": 3307})
    assert answer["status"] == "approved"
    rows = app.connections()
    assert list(rows) == [answer["target_id"]] and answer["target_id"] != old
    row = rows[answer["target_id"]]
    assert (row["port"], row["environment"], row["username"], row["saved_login"]) == (3307, "Staging", "analyst", "none")
    assert not app.vault.entries
    assert "port 3306" in app.box.shown[-1] and "Port:  3307" in app.box.shown[-1]


def test_a_trust_change_on_the_same_server_is_accepted(make, tmp_path):
    from tls_test_ca import ca_pem

    app = make()
    old = app.add()
    answer = app.decide("/desktop/edit", {**ADD, "target_id": old, "trust": "bundle", "ca_pem": ca_pem()})
    assert answer["status"] == "approved", answer
    assert app.connections()[answer["target_id"]]["trust"] == "bundle"
    # Editing again keeps the stored bundle without choosing the file again.
    again = app.decide("/desktop/edit", {**ADD, "target_id": answer["target_id"], "port": 3310, "trust": "bundle"})
    assert again["status"] == "approved", again


def test_a_declined_or_failed_change_keeps_the_old_connection(make, monkeypatch):
    app = make()
    old = app.add()
    app.save_login(old)
    app.box.answer = False
    assert app.decide("/desktop/edit", {**ADD, "target_id": old, "port": 3307})["status"] == "declined"
    app.box.answer = True

    def fail(*args, **kwargs):
        raise RegistryPersistenceError("registry_write_failed")

    monkeypatch.setattr(app.desktop.runtime.registry_store, "save", fail)
    assert app.decide("/desktop/edit", {**ADD, "target_id": old, "port": 3307})["status"] == "failed"
    assert list(app.connections()) == [old] and app.connections()[old]["saved_login"] == "saved"
    assert old not in app.desktop.runtime.deleted_target_ids


def test_an_unchanged_or_occupied_destination_is_refused(make):
    app = make()
    first = app.add()
    app.add(host="two.example.test")
    assert app.post("/desktop/edit", {**ADD, "target_id": first}).json()["error_code"] == "company_target_unchanged"
    taken = app.post("/desktop/edit", {**ADD, "target_id": first, "host": "two.example.test"})
    assert taken.json()["error_code"] == "company_target_exists"
    assert not app.box.shown[2:]


# ---------------------------------------------------------------- the connection test

def _certificates(directory):
    now = datetime.datetime.now(datetime.timezone.utc)

    def name(common):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

    def build(subject, issuer, public, signer, *extensions):
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public)
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(days=1))
                   .not_valid_after(now + datetime.timedelta(days=2)))
        for extension, critical in extensions:
            builder = builder.add_extension(extension, critical=critical)
        return builder.sign(signer, hashes.SHA256())

    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca = build(name("Test CA"), name("Test CA"), ca_key.public_key(), ca_key,
               (x509.BasicConstraints(ca=True, path_length=None), True))
    leaf = build(name(HOST), name("Test CA"), key.public_key(), ca_key,
                 (x509.SubjectAlternativeName([x509.DNSName(HOST)]), False))
    (directory / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (directory / "server.pem").write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def _packet(sequence: int, payload: bytes) -> bytes:
    return struct.pack("<I", len(payload))[:3] + bytes([sequence]) + payload


def _read(stream) -> bytes | None:
    header = stream.read(4)
    if len(header) < 4:
        return None
    return stream.read(int.from_bytes(header[:3], "little"))


class FakeMySQL:
    """Speaks enough of the protocol to sign a client in over TLS, then records what
    else the client sends."""

    def __init__(self, directory, *, tls=True, refuse: int | None = None, greeting_error: int | None = None):
        self.tls, self.refuse, self.greeting_error = tls, refuse, greeting_error
        self.after_login: list[bytes] = []
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(directory / "server.pem")
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.settimeout(10)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            sock, _ = self.listener.accept()
        except OSError:
            return
        sock.settimeout(10)
        with sock:
            try:
                self._talk(sock)
            except (OSError, ssl.SSLError):
                pass

    def _error(self, number: int) -> bytes:
        return b"\xff" + struct.pack("<H", number) + b"#HY000refused"

    def _talk(self, sock):
        if self.greeting_error:
            sock.sendall(_packet(0, self._error(self.greeting_error)))
            return
        capabilities = 0x1 | 0x200 | 0x2000 | 0x8000 | 0x80000 | (0x800 if self.tls else 0)
        sock.sendall(_packet(0, b"\x0a8.0.36\x00" + struct.pack("<I", 7) + b"abcdefgh\x00"
                             + struct.pack("<HBHHB", capabilities & 0xFFFF, 45, 2, capabilities >> 16, 21)
                             + b"\x00" * 10 + b"ijklmnopqrst\x00" + b"mysql_native_password\x00"))
        if not self.tls:
            sock.recv(1)
            return
        stream = sock.makefile("rb", buffering=0)
        _read(stream)  # SSLRequest
        with self.context.wrap_socket(sock, server_side=True) as secure:
            reader = secure.makefile("rb")
            if _read(reader) is None:  # handshake response with the login
                return
            if self.refuse:
                secure.sendall(_packet(3, self._error(self.refuse)))
                return
            secure.sendall(_packet(3, b"\x00\x00\x00\x02\x00\x00\x00"))
            while (payload := _read(reader)) is not None:
                self.after_login.append(payload)

    def close(self):
        try:
            self.listener.shutdown(socket.SHUT_RDWR)  # Linux: close alone leaves accept() listening
        except OSError:
            pass  # Windows and macOS refuse this on a listening socket
        self.listener.close()
        self.thread.join(10)


@pytest.fixture
def probe(make, tmp_path, monkeypatch):
    """(app, target_id, start a server) with the approved destination routed to it."""
    certificates = tmp_path / "certs"
    certificates.mkdir()
    _certificates(certificates)
    app = make(CONNECTOR_TLS_CA=str(certificates / "ca.pem"))
    target = app.add(trust="configured")
    servers = []

    def start(**behaviour):
        fake = FakeMySQL(certificates, **behaviour)
        servers.append(fake)
        monkeypatch.setattr(app.desktop.runtime, "resolve_and_validate_approved_company_target",
                            lambda target_id: server.CompanyTargetDestination(
                                HOST, "127.0.0.1", socket.AF_INET, fake.port, target_id))
        return fake

    yield app, target, start
    for fake in servers:
        fake.close()


def run_test(app, target, **login):
    body = {"target_id": target, **(login or {"username": "analyst", "password": PASSWORD})}
    answer = app.post("/desktop/test", body)
    assert answer.status_code == 200, answer.text
    assert PASSWORD not in answer.text
    result = answer.json()["result"]
    return result, {stage["stage"]: stage["status"] for stage in result["stages"]}


def test_a_successful_test_signs_in_over_tls_and_sends_no_sql(probe):
    app, target, start = probe
    fake = start()
    result, stages = run_test(app, target)
    fake.thread.join(10)
    assert result["ok"] is True and result["code"] is None, result
    assert set(stages.values()) == {"passed"} and result["tls_version"].startswith("TLS")
    # COM_QUIT and nothing else: no COM_QUERY, so no SQL of any kind.
    assert fake.after_login == [b"\x01"]
    assert app.connections()[target]["last_test"]["ok"] is True
    assert PASSWORD not in files(app)


def test_the_test_can_use_the_saved_login(probe):
    app, target, start = probe
    fake = start()
    app.save_login(target)
    result, _ = run_test(app, target, saved_login=True)
    fake.thread.join(10)
    assert result["ok"] is True and fake.after_login == [b"\x01"]


@pytest.mark.parametrize("behaviour,code,passed,failed", [
    ({"refuse": 1045}, "auth_failed", ["dns", "trust", "tcp", "handshake", "tls"], "authentication"),
    ({"tls": False}, "tls_not_offered", ["dns", "trust", "tcp", "handshake"], "tls"),
    ({"greeting_error": 1130}, "host_not_allowed", ["dns", "trust", "tcp"], "handshake"),
])
def test_each_failure_reports_only_the_stages_that_completed(probe, behaviour, code, passed, failed):
    app, target, start = probe
    fake = start(**behaviour)
    result, stages = run_test(app, target)
    assert (result["ok"], result["code"]) == (False, code)
    assert [name for name, state in stages.items() if state == "passed"] == passed
    assert stages[failed] == "failed" and not fake.after_login


def test_an_untrusted_certificate_fails_at_tls_and_the_login_is_not_sent(probe, tmp_path):
    from tls_test_ca import ca_pem

    app, target, start = probe
    fake = start()
    (tmp_path / "certs" / "ca.pem").write_text(ca_pem(), encoding="ascii")
    result, stages = run_test(app, target)
    assert result["code"] == "tls_verification_failed"
    assert (stages["handshake"], stages["tls"], stages["authentication"]) == ("passed", "failed", "not_reached")
    assert not fake.after_login


def test_a_refused_connection_and_a_dns_change_are_reported(probe, monkeypatch):
    app, target, start = probe
    fake = start()
    fake.close()
    result, stages = run_test(app, target)
    assert not result["ok"] and stages["tcp"] == "failed" and stages["handshake"] == "not_reached"

    def changed(target_id):
        raise server.CompanyTargetOperationError("dns_identity_mismatch", 409)

    monkeypatch.setattr(app.desktop.runtime, "resolve_and_validate_approved_company_target", changed)
    result, stages = run_test(app, target)
    assert result["code"] == "dns_identity_mismatch" and stages["dns"] == "failed"


def test_the_probe_connection_refuses_every_command():
    connection = server._ProbeConnection(defer_connect=True, host=HOST, user="u", password="p")
    with pytest.raises(RuntimeError):
        connection.query("SELECT 1")


def test_only_one_test_runs_at_a_time(probe):
    app, target, _ = probe
    app.desktop._testing.acquire()
    try:
        answer = app.post("/desktop/test", {"target_id": target, "username": "a", "password": "b"})
        assert answer.json()["error_code"] == "test_already_running"
    finally:
        app.desktop._testing.release()


def test_stored_settings_hold_only_the_listed_fields(make):
    app = make()
    target = app.add()
    app.profile(target, username="analyst", environment="Test")
    app.save_login(target)
    document = json.loads((app.data / "company-profiles.json").read_text(encoding="utf-8"))
    assert set(document["profiles"][target]) <= {"environment", "username", "database", "connect_timeout", "last_test", "default"}
