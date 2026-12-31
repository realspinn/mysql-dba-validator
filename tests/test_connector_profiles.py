"""Connection profiles: real TLS, SSH and MySQL protocol handshakes against throwaway
servers (tests/connector_servers.py)."""

from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from connector import cloud_tokens, server as connector_server, ssh_tunnel
from connector.access import (
    ACCESS_KIND,
    AccessError,
    AccessStore,
    Profile,
    SshSettings,
    TargetAccess,
    access_path,
    check_local_path,
    fingerprint,
)
from connector.policy import CompanyTarget
from connector.registry_store import RegistryPersistenceError, TargetRegistryStore
from connector.server import ConnectorRuntime, create_app
from tests.connector_servers import DB_HOST, SSH_HOST, FakeMySQL, FakeSSH, Pki, ssh_key_file

USER, PASSWORD, SSH_PASSWORD = "dba", "secret-password", "ssh-password"
ORIGIN = "http://127.0.0.1:8420"


@pytest.fixture(autouse=True)
def loopback_names(monkeypatch):
    """The test host names resolve to loopback, which the connector normally refuses."""
    real = socket.getaddrinfo
    addresses = {DB_HOST: "127.0.0.1", SSH_HOST: "127.0.0.1"}

    def resolve(host, port, *args, **kwargs):
        return real(addresses.get(host, host), port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(connector_server, "_is_unsafe_company_destination_ip", lambda ip, host=None: False)
    yield addresses
    ssh_tunnel.close_all()


@pytest.fixture
def pki(tmp_path):
    folder = tmp_path / "pki"
    folder.mkdir()
    return Pki(folder)


@pytest.fixture
def mysql(pki):
    server = FakeMySQL(pki, password=PASSWORD)
    yield server
    server.close()


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "id_ed25519"
    return str(path), ssh_key_file(path)


@pytest.fixture
def bastion(mysql, key_file):
    server = FakeSSH(lambda destination: ("127.0.0.1", mysql.port), public_key=key_file[1])
    yield server
    server.close()


def make_runtime(tmp_path, pki, port):
    runtime = ConnectorRuntime(
        allowed_origins=[ORIGIN], company_tls_ca_path=pki.ca_path,
        registry_store=TargetRegistryStore(tmp_path / "connector-targets.json"))
    runtime.load_registry()
    runtime.register_company_target(CompanyTarget(
        target_id="prod", display_name="Production", host=DB_HOST, port=port,
        tls_required=True, approval_state="pending"))
    runtime.approve_company_target("prod")
    return runtime


@pytest.fixture
def runtime(tmp_path, pki, mysql):
    return make_runtime(tmp_path, pki, mysql.port)


def ssh_settings(bastion, key_path=None, method="key", **changes):
    values = dict(
        host=SSH_HOST, port=bastion.port, user="jump", method=method,
        key_path=key_path if method == "key" else None,
        host_key_type=bastion.host_key.get_name(),
        host_key=base64.b64encode(bastion.host_key.asbytes()).decode(), addresses=("127.0.0.1",))
    return SshSettings(**{**values, **changes})


def use(runtime, profile, target_id="prod"):
    target = runtime.get_company_target(target_id)
    previous = runtime.access.get(target_id)
    profiles = dict(previous.profiles) if previous else {}
    profiles[profile.profile_id] = profile
    runtime.save_access(target_id, TargetAccess(target.host, target.port, profile.profile_id, profiles))


def profile(**changes):
    return Profile(**{"profile_id": "p-00000001", "name": "Test", **changes})


def connect(runtime, password=PASSWORD, username=USER):
    destination = runtime.resolve_and_validate_approved_company_target("prod")
    return runtime.connect_company_target_mysql(destination, username=username, password=password)


def probe(runtime, password=PASSWORD, username=USER):
    result = runtime.probe_company_target("prod", username=username, password=password)
    return result, {stage["stage"]: stage["status"] for stage in result["stages"]}


def refused(runtime, code, **login):
    with pytest.raises(ValueError) as raised:
        connect(runtime, **login)
    assert str(raised.value) == code


def settled(condition):
    deadline = time.time() + 5
    while not condition() and time.time() < deadline:
        time.sleep(0.02)
    assert condition()


# ------------------------------------------------------------------ direct, unchanged

def test_without_a_profile_the_connection_is_direct_with_the_password(runtime, mysql):
    connect(runtime).close()
    assert mysql.received_passwords == [PASSWORD]
    assert "SET SESSION TRANSACTION READ ONLY" in mysql.queries
    assert not access_path(runtime.registry_store.path).exists()


def test_read_only_is_still_required(runtime, mysql):
    mysql.read_only = b"0"
    refused(runtime, "database_connection_failed")


def test_a_wrong_server_certificate_is_refused(tmp_path, runtime, mysql):
    other = tmp_path / "other"
    other.mkdir()
    runtime.company_tls_ca_path = Pki(other, "Some other CA").ca_path
    refused(runtime, "tls_verification_failed")
    assert mysql.received_passwords == []


# ------------------------------------------------------------------ SSH

def test_ssh_key_tunnel_reaches_the_approved_address_with_end_to_end_tls(runtime, mysql, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    connection = connect(runtime)
    assert bastion.forwards == [("127.0.0.1", mysql.port)]
    assert ssh_tunnel.live_count() == 1
    connection.close()
    # Closing the MySQL connection closes the tunnel and the SSH session.
    settled(lambda: ssh_tunnel.live_count() == 0 and not bastion.active() and mysql.open_sessions == 0)


def test_ssh_test_reports_each_stage(runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    result, stages = probe(runtime)
    assert result["ok"], result
    assert list(stages) == ["dns", "trust", "ssh_host", "ssh_auth", "tcp", "handshake", "tls", "authentication"]
    assert set(stages.values()) == {"passed"}
    settled(lambda: ssh_tunnel.live_count() == 0 and not bastion.active())


def test_a_changed_host_key_stops_before_any_login_attempt(runtime, mysql, bastion, key_file):
    other = FakeSSH(lambda d: ("127.0.0.1", mysql.port))
    other.close()
    use(runtime, profile(transport="ssh", ssh=ssh_settings(
        bastion, key_file[0], host_key=base64.b64encode(other.host_key.asbytes()).decode())))
    refused(runtime, "ssh_host_key_mismatch")
    result, stages = probe(runtime)
    assert stages["ssh_host"] == "failed" and stages["ssh_auth"] == "not_reached"
    assert bastion.auth_attempts == [] and mysql.received_passwords == []


@pytest.mark.parametrize("case", ["unknown_key", "wrong_user", "missing_file", "not_a_key"])
def test_ssh_key_failures(tmp_path, runtime, bastion, key_file, case):
    path, changes = key_file[0], {}
    if case == "unknown_key":
        path = str(tmp_path / "other_key")
        ssh_key_file(Path(path))
    elif case == "wrong_user":
        changes = {"user": "intruder"}
    elif case == "missing_file":
        path = str(tmp_path / "absent")
    else:
        path = str(tmp_path / "junk")
        Path(path).write_text("not a key")
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, path, **changes)))
    refused(runtime, {"unknown_key": "ssh_auth_failed", "wrong_user": "ssh_auth_failed",
                      "missing_file": "ssh_key_unavailable", "not_a_key": "ssh_key_invalid"}[case])
    assert ssh_tunnel.live_count() == 0


def test_an_encrypted_key_needs_its_passphrase_which_stays_in_memory(tmp_path, runtime, mysql):
    path = tmp_path / "encrypted"
    public = ssh_key_file(path, "open sesame")
    bastion = FakeSSH(lambda d: ("127.0.0.1", mysql.port), public_key=public)
    chosen = profile(transport="ssh", ssh=ssh_settings(bastion, str(path)))
    use(runtime, chosen)
    refused(runtime, "ssh_passphrase_required")
    runtime.set_profile_secrets("prod", chosen, ssh="wrong")
    refused(runtime, "ssh_key_invalid")
    runtime.set_profile_secrets("prod", chosen, ssh="open sesame")
    connect(runtime).close()
    stored = access_path(runtime.registry_store.path).read_text()
    assert "open sesame" not in stored and "PRIVATE KEY" not in stored and PASSWORD not in stored
    # Any change to the profile forgets what was typed for it.
    use(runtime, replace(chosen, ssh=replace(chosen.ssh, user="jump2")))
    assert runtime.access_secrets == {}
    bastion.close()


def test_ssh_password(runtime, bastion):
    chosen = profile(transport="ssh", ssh=ssh_settings(bastion, method="password"))
    use(runtime, chosen)
    refused(runtime, "ssh_secret_required")
    runtime.set_profile_secrets("prod", chosen, ssh="nope")
    refused(runtime, "ssh_auth_failed")
    runtime.set_profile_secrets("prod", chosen, ssh=SSH_PASSWORD)
    connect(runtime).close()
    runtime.shutdown()
    assert runtime.access_secrets == {}


def test_ssh_agent_offers_only_the_approved_key(tmp_path, monkeypatch, runtime, bastion, key_file):
    other = ssh_key_file(tmp_path / "another")

    class Agent:
        def get_keys(self):
            return (other, key_file[1])

        def close(self):
            pass

    monkeypatch.setattr(ssh_tunnel.paramiko, "Agent", Agent)
    approved = fingerprint(base64.b64encode(key_file[1].asbytes()).decode())
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, method="agent", agent_fingerprint=approved)))
    connect(runtime).close()
    assert bastion.auth_attempts and len(set(bastion.auth_attempts)) == 1
    use(runtime, profile(transport="ssh", ssh=ssh_settings(
        bastion, method="agent", agent_fingerprint="SHA256:" + "A" * 43)))
    refused(runtime, "ssh_agent_key_not_found")


def test_a_bastion_whose_addresses_changed_is_not_contacted(runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0], addresses=("192.0.2.10",))))
    refused(runtime, "ssh_dns_identity_mismatch")
    assert bastion.transports == []


def test_an_unsafe_bastion_address_is_refused(monkeypatch, runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    destination = runtime.resolve_and_validate_approved_company_target("prod")
    monkeypatch.setattr(connector_server, "_is_unsafe_company_destination_ip", lambda ip, host=None: True)
    with pytest.raises(ValueError) as raised:
        runtime.connect_company_target_mysql(destination, username=USER, password=PASSWORD)
    assert str(raised.value) == "ssh_dns_failed"
    assert bastion.transports == []


def test_a_database_dns_change_still_stops_an_ssh_connection(runtime, bastion, key_file, loopback_names):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    loopback_names[DB_HOST] = "127.0.0.2"
    refused(runtime, "dns_identity_mismatch")
    assert bastion.transports == []


def test_ssh_that_never_answers_times_out(monkeypatch, runtime, bastion, key_file):
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    monkeypatch.setattr(ssh_tunnel, "SSH_TIMEOUT_SECONDS", 0.5)
    use(runtime, profile(transport="ssh", ssh=ssh_settings(
        bastion, key_file[0], port=silent.getsockname()[1])))
    refused(runtime, "ssh_handshake_failed")
    silent.close()


def test_an_interrupted_tunnel_ends_the_mysql_connection(runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    connection = connect(runtime)
    bastion.drop()
    with pytest.raises(Exception):
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchall()
    settled(lambda: ssh_tunnel.live_count() == 0)


def test_shutting_down_closes_open_tunnels(runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    connect(runtime)
    runtime.shutdown()
    settled(lambda: ssh_tunnel.live_count() == 0 and not bastion.active())


def test_host_key_fetch_sends_no_login(bastion):
    key_type, blob = ssh_tunnel.fetch_host_key("127.0.0.1", socket.AF_INET, bastion.port)
    assert base64.b64decode(blob) == bastion.host_key.asbytes() and key_type == "ssh-rsa"
    assert bastion.auth_attempts == []


# ------------------------------------------------------------------ client certificates

def test_a_profile_client_certificate_is_presented(tmp_path, pki):
    mysql = FakeMySQL(pki, password=PASSWORD, require_client_cert=True)
    runtime = make_runtime(tmp_path, pki, mysql.port)
    with pytest.raises(ValueError):
        connect(runtime)
    cert, key = pki.client()
    use(runtime, profile(client_cert_path=cert, client_key_path=key))
    connect(runtime).close()
    assert mysql.client_certificates
    mysql.close()


def test_an_encrypted_client_key_never_prompts(tmp_path, pki):
    mysql = FakeMySQL(pki, password=PASSWORD, require_client_cert=True)
    runtime = make_runtime(tmp_path, pki, mysql.port)
    cert, key = pki.client(passphrase="key phrase")
    chosen = profile(client_cert_path=cert, client_key_path=key)
    use(runtime, chosen)
    refused(runtime, "client_certificate_unusable")
    runtime.set_profile_secrets("prod", chosen, client_key="key phrase")
    connect(runtime).close()
    mysql.close()


@pytest.mark.parametrize("case", ["expired", "missing", "mismatched"])
def test_unusable_client_certificates(tmp_path, pki, runtime, mysql, case):
    cert, key = pki.client(expired=case == "expired")
    if case == "missing":
        cert = str(tmp_path / "absent.crt")
    elif case == "mismatched":
        key = pki.client("second")[1]
    use(runtime, profile(client_cert_path=cert, client_key_path=key))
    refused(runtime, "client_certificate_expired" if case == "expired" else "client_certificate_unusable")
    assert mysql.received_passwords == []


# ------------------------------------------------------------------ tokens

def aws_profile():
    return profile(auth="aws_iam", username=USER, aws_region="eu-west-1", aws_profile="prod-sso")


def test_a_token_is_sent_as_the_password_and_never_replaced_by_one(monkeypatch, runtime, mysql):
    token = "db.company.test:3306/?Action=connect&X-Amz-Signature=" + "a" * 900
    mysql.password = token
    calls = []
    monkeypatch.setattr(cloud_tokens, "fetch_token", lambda *a: calls.append(a) or token)
    use(runtime, aws_profile())
    connect(runtime, password="").close()
    assert mysql.received_passwords == [token] and calls[0][1:] == (DB_HOST, mysql.port)
    refused(runtime, "password_not_used", password=PASSWORD)
    refused(runtime, "profile_username_mismatch", password="", username="someone")
    assert mysql.received_passwords == [token]
    result, stages = probe(runtime, password="")
    assert result["ok"] and stages["token"] == "passed"
    assert token not in json.dumps(result)


def test_an_expired_cloud_session_does_not_fall_back(monkeypatch, runtime, mysql):
    def fail(*args):
        raise cloud_tokens.TokenError("cloud_login_required")

    monkeypatch.setattr(cloud_tokens, "fetch_token", fail)
    use(runtime, aws_profile())
    refused(runtime, "cloud_login_required", password="")
    result, stages = probe(runtime, password="")
    assert stages["token"] == "failed" and stages["tcp"] == "not_reached"
    assert mysql.received_passwords == []


def test_a_password_profile_refuses_an_empty_password(runtime, mysql):
    refused(runtime, "password_required", password="")
    assert mysql.received_passwords == []


def fake_cli(folder, name, script):
    """A command line tool on PATH that runs a Python script."""
    folder.mkdir(exist_ok=True)
    body = folder / f"{name}.py"
    body.write_text(script, encoding="utf-8")
    if os.name == "nt":
        (folder / f"{name}.cmd").write_text(f'@"{sys.executable}" "{body}" %*\r\n', encoding="utf-8")
    else:
        tool = folder / name
        tool.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{body}" "$@"\n', encoding="utf-8")
        tool.chmod(0o755)


def test_the_aws_cli_gets_fixed_arguments(tmp_path, monkeypatch):
    fake_cli(tmp_path / "bin", "aws", "import sys\nprint('|'.join(sys.argv[1:]))\n")
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ["PATH"])
    token = cloud_tokens.fetch_token(aws_profile(), DB_HOST, 3306)
    assert token == ("rds|generate-db-auth-token|--hostname|db.company.test|--port|3306|--region|"
                     "eu-west-1|--username|dba|--profile|prod-sso")


@pytest.mark.parametrize("script, code", [
    ("import sys\nsys.stderr.write('secret detail')\nsys.exit(255)\n", "cloud_login_required"),
    ("print('two words')\n", "token_unavailable"),
    ("print('x' * 9000)\n", "token_unavailable"),
    ("import time\ntime.sleep(30)\n", "token_timeout"),
])
def test_cli_failures_give_only_a_code(tmp_path, monkeypatch, script, code):
    fake_cli(tmp_path / "bin", "az", script)
    monkeypatch.setattr(cloud_tokens, "CLI_TIMEOUT_SECONDS", 3 if code != "token_timeout" else 1)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ["PATH"])
    with pytest.raises(cloud_tokens.TokenError) as raised:
        cloud_tokens.fetch_token(profile(auth="azure_entra", username="a@b.com"), DB_HOST, 3306)
    assert str(raised.value) == code


def test_a_tool_in_the_current_folder_is_never_run(tmp_path, monkeypatch):
    fake_cli(tmp_path / "here", "aws", "print('planted')\n")
    monkeypatch.chdir(tmp_path / "here")
    path = os.pathsep.join([".", "", str(tmp_path / "here")])
    assert cloud_tokens.find_executable("aws", path) is None
    monkeypatch.setenv("PATH", path)
    with pytest.raises(cloud_tokens.TokenError) as raised:
        cloud_tokens.fetch_token(aws_profile(), DB_HOST, 3306)
    assert str(raised.value) == "aws_cli_not_found"


@pytest.mark.parametrize("changes", [
    {"username": "dba&calc"}, {"username": "-x"}, {"username": "a b"}, {"aws_region": "eu-west-1 & x"},
    {"aws_profile": "%PATH%"}, {"aws_profile": "--debug"},
])
def test_aws_values_a_shell_could_read_are_refused(runtime, changes):
    use(runtime, replace(aws_profile(), **changes))
    with pytest.raises(ValueError) as raised:
        connect(runtime, password="", username=changes.get("username", USER))
    assert str(raised.value).startswith("invalid_aws_")


# ------------------------------------------------------------------ storage and fail-closed

def test_profiles_survive_a_restart(tmp_path, pki, runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    again = ConnectorRuntime(company_tls_ca_path=pki.ca_path, registry_store=runtime.registry_store)
    again.load_registry()
    assert again.access == runtime.access
    connect(again).close()
    assert bastion.forwards


def test_an_existing_registry_needs_no_migration(tmp_path, pki, mysql, runtime):
    before = runtime.registry_store.path.read_bytes()
    again = ConnectorRuntime(company_tls_ca_path=pki.ca_path, registry_store=runtime.registry_store)
    again.load_registry()
    connect(again).close()
    assert again.access == {} and again.registry_store.path.read_bytes() == before


@pytest.mark.parametrize("content", [
    "not json", json.dumps({"kind": ACCESS_KIND, "schema_version": 2, "targets": {}}),
    json.dumps({"kind": ACCESS_KIND, "schema_version": 1, "targets": {"prod": {"password": "x"}}}),
])
def test_an_unreadable_profile_file_stops_company_connections(pki, runtime, mysql, content):
    access_path(runtime.registry_store.path).write_text(content)
    again = ConnectorRuntime(company_tls_ca_path=pki.ca_path, registry_store=runtime.registry_store)
    again.load_registry()
    refused(again, "connection_profiles_unavailable")
    assert probe(again)[0]["code"] == "connection_profiles_unavailable"
    assert mysql.received_passwords == []
    with pytest.raises(AccessError):
        again.save_access("prod", None)
    assert access_path(runtime.registry_store.path).read_text() == content


@pytest.mark.parametrize("damage", [
    {"ssh": None}, {"transport": "proxy"}, {"transport": "direct"}, {"auth": "kerberos"},
    {"ssh.host_key": "not base64"}, {"ssh.host_key": ""}, {"ssh.host_key_type": "ssh-dss"},
    {"ssh.addresses": [1]}, {"ssh.port": "22"},
])
def test_a_damaged_profile_is_never_read_as_a_direct_one(pki, runtime, mysql, bastion, damage):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, method="password")))
    path = access_path(runtime.registry_store.path)
    document = json.loads(path.read_text())
    record = document["targets"]["prod"]["profiles"]["p-00000001"]
    for name, value in damage.items():
        if name.startswith("ssh."):
            record["ssh"][name[4:]] = value
        else:
            record[name] = value
    path.write_text(json.dumps(document))
    again = ConnectorRuntime(company_tls_ca_path=pki.ca_path, registry_store=runtime.registry_store)
    again.load_registry()
    refused(again, "connection_profiles_unavailable")
    assert mysql.received_passwords == []


@pytest.mark.parametrize("changes", [{"transport": "ssh"}, {"transport": "proxy"}])
def test_the_transport_step_refuses_a_profile_it_cannot_carry_out(runtime, changes):
    with pytest.raises(AccessError, match="connection_profiles_unavailable"):
        runtime._open_transport(None, profile(**changes), 5)


def test_profiles_for_another_destination_are_refused(runtime):
    runtime.save_access("prod", TargetAccess("other.company.test", 3306, "p-00000001",
                                             {"p-00000001": profile()}))
    refused(runtime, "profile_destination_mismatch")


@pytest.mark.parametrize("path", [
    r"\\fileserver\share\key", "//fileserver/share/key", r"\\?\C:\key", r"\\.\pipe\x", "relative/key",
    "", r"C:key", r"C:\key:stream",
])
def test_network_and_relative_paths_are_refused_without_touching_them(monkeypatch, path):
    monkeypatch.setattr(os, "stat", lambda *a, **k: pytest.fail("the path was opened"))
    with pytest.raises(AccessError):
        check_local_path(path)


def test_removing_a_connection_removes_its_profiles_and_secrets(runtime, bastion):
    chosen = profile(transport="ssh", ssh=ssh_settings(bastion, method="password"))
    use(runtime, chosen)
    runtime.set_profile_secrets("prod", chosen, ssh=SSH_PASSWORD)
    runtime.delete_company_target("prod")
    assert runtime.access == {} and runtime.access_secrets == {}
    assert AccessStore(access_path(runtime.registry_store.path)).load() == {}


def test_a_failed_removal_keeps_the_profile_in_force(monkeypatch, runtime, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))

    def fail(*args, **kwargs):
        raise RegistryPersistenceError("registry_write_failed")

    monkeypatch.setattr(runtime.registry_store, "save", fail)
    with pytest.raises(RegistryPersistenceError):
        runtime.delete_company_target("prod")
    assert runtime.active_profile("prod").ssh is not None
    assert "prod" in AccessStore(access_path(runtime.registry_store.path)).load()


def replace_destination(runtime, port):
    runtime.approval_notifier = lambda text: None
    token = runtime.create_session_for_pairing_token(runtime.issue_browser_pairing_token(), ORIGIN)
    body = connector_server.TargetRequestBody(display_name="Production", host=DB_HOST, port=port,
                                              trust="configured")
    request = runtime.create_target_request(token, body, replaces="prod")
    return lambda: runtime.confirm_target_request(token, request.request_id, request.code)


def test_editing_a_connection_carries_its_profiles(runtime, mysql, bastion, key_file):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    new = replace_destination(runtime, mysql.port + 1)()
    moved = runtime.active_profile(new.target_id)
    assert moved.ssh is not None and runtime.access[new.target_id].port == mysql.port + 1
    assert list(runtime.access) == [new.target_id]


@pytest.mark.parametrize("failing", ["access", "registry"])
def test_a_failed_edit_never_leaves_a_direct_connection(monkeypatch, runtime, mysql, bastion, key_file, failing):
    use(runtime, profile(transport="ssh", ssh=ssh_settings(bastion, key_file[0])))
    confirm = replace_destination(runtime, mysql.port + 1)

    def fail(*args, **kwargs):
        raise (AccessError("access_write_failed") if failing == "access"
               else RegistryPersistenceError("registry_write_failed"))

    monkeypatch.setattr(runtime.access_store if failing == "access" else runtime.registry_store, "save", fail)
    with pytest.raises(Exception):
        confirm()
    assert list(runtime.company_targets.targets) == ["prod"]
    assert list(runtime.access) == ["prod"] and runtime.active_profile("prod").ssh is not None


def test_changing_the_profile_discards_discovery(runtime):
    token = runtime.create_session_for_pairing_token(runtime.issue_browser_pairing_token(), ORIGIN)
    runtime.discover_company_databases("prod", username=USER, password=PASSWORD, session_token=token)
    assert runtime.company_database_scopes
    use(runtime, profile())
    assert not runtime.company_database_scopes


# ------------------------------------------------------------------ routes and leaks

def test_routes_report_profile_codes_and_no_secrets(runtime, bastion, caplog):
    chosen = profile(transport="ssh", ssh=ssh_settings(bastion, method="password"))
    use(runtime, chosen)
    runtime.set_profile_secrets("prod", chosen, ssh="wrong-ssh-secret")
    client = TestClient(create_app(runtime=runtime), base_url="http://127.0.0.1:8765")
    token = runtime.create_session_for_pairing_token(runtime.issue_browser_pairing_token(), ORIGIN)
    headers = {"origin": ORIGIN, "authorization": f"Bearer {token}"}
    response = client.post("/company/targets/prod/databases", headers=headers,
                           json={"username": USER, "password": PASSWORD})
    assert response.json()["error_code"] == "ssh_auth_failed"
    everything = response.text + caplog.text
    for secret in (PASSWORD, "wrong-ssh-secret", SSH_PASSWORD, "127.0.0.1:%d" % bastion.port):
        assert secret not in everything
    # A token profile takes no password, a password profile needs one.
    empty = client.post("/company/targets/prod/databases", headers=headers, json={"username": USER})
    assert empty.status_code == 400
    # Nothing about the route lets a request choose the path to the database.
    extra = client.post("/company/targets/prod/databases", headers=headers,
                        json={"username": USER, "password": PASSWORD, "ssh": {"host": "evil.example"}})
    assert extra.status_code == 400


def test_the_public_demo_has_no_connector_routes():
    from backend import main

    paths = [getattr(route, "path", "") for route in main.app.routes]
    assert not [path for path in paths if path.startswith(("/company", "/api/connector"))]
