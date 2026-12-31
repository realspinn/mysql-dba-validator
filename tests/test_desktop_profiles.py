"""Connection profiles in the desktop application: what needs a confirmation box, what the
page can see, saved logins and secrets."""

from __future__ import annotations

import json

import pytest

from connector import ssh_tunnel
from connector.access import access_path
from tests.connector_servers import DB_HOST, SSH_HOST, FakeMySQL, FakeSSH, Pki, ssh_key_file
from tests.test_connector_profiles import loopback_names  # noqa: F401 - fixture
from tests.test_connector_settings import PASSWORD, App, Box, Vault

USER, SSH_PASSWORD = "analyst", "ssh-password"


class Boxes(Box):
    """Answers each confirmation box in turn; `answers` holds the ones still to come."""

    def __init__(self):
        super().__init__()
        self.answers: list[bool] = []

    def __call__(self, title, text):
        self.shown.append(title + "\n" + text)
        return self.answers.pop(0) if self.answers else True


@pytest.fixture
def servers(tmp_path, loopback_names):  # noqa: F811
    folder = tmp_path / "pki"
    folder.mkdir()
    pki = Pki(folder)
    mysql = FakeMySQL(pki, password=PASSWORD)
    key = tmp_path / "id_ed25519"
    bastion = FakeSSH(lambda d: ("127.0.0.1", mysql.port), public_key=ssh_key_file(key))
    yield pki, mysql, bastion, str(key)
    bastion.close()
    mysql.close()


@pytest.fixture
def app(tmp_path, servers):
    made = App(tmp_path, Vault(), Boxes())
    made.target = made.add(host=DB_HOST, port=servers[1].port, trust="bundle",
                           ca_pem=open(servers[0].ca_path).read())
    made.box.shown.clear()
    yield made
    made.close()


def ssh_body(app, servers, method="key", **changes):
    ssh = {"host": SSH_HOST, "port": servers[2].port, "user": "jump", "method": method}
    if method == "key":
        ssh["key_path"] = servers[3]
    return {"target_id": app.target, "name": "Bastion", "transport": "ssh", "auth": "password",
            "username": USER, "ssh": ssh, **changes}


def row(app):
    return app.connections()[app.target]


def add_profile(app, body):
    outcome = app.decide("/desktop/access-save", body)
    assert outcome["status"] == "approved", outcome
    return row(app)["profiles"][-1]["profile_id"] if "profile_id" not in body else body["profile_id"]


def use(app, profile_id):
    response = app.post("/desktop/access-use", {"target_id": app.target, "profile_id": profile_id})
    assert response.status_code == 200, response.text


def run_test(app, password=PASSWORD):
    body = {"target_id": app.target, "username": USER, "password": password}
    return app.post("/desktop/test", body).json()


def test_an_ssh_profile_takes_two_boxes_and_is_not_switched_to(app, servers):
    add_profile(app, ssh_body(app, servers))
    contact, trust = app.box.shown
    assert SSH_HOST in contact and "No login is sent yet" in contact and "127.0.0.1" in contact
    unwrapped = trust.replace("\n    ", "")  # long values are wrapped, never cut
    assert "SHA256:" in trust and SSH_HOST in trust and "id_ed25519" in unwrapped
    assert servers[2].auth_attempts == []
    listed = row(app)
    assert listed["active_profile"] is None and listed["profiles"][0]["ssh"]["host_fingerprint"].startswith("SHA256:")
    assert "host_key" not in listed["profiles"][0]["ssh"]
    use(app, listed["profiles"][0]["profile_id"])
    result = run_test(app)["result"]
    assert result["ok"], result
    assert servers[2].forwards == [("127.0.0.1", servers[1].port)]


@pytest.mark.parametrize("answers", [[False], [True, False]])
def test_declining_either_box_saves_nothing(app, servers, answers):
    app.box.answers = list(answers)
    assert app.decide("/desktop/access-save", ssh_body(app, servers))["status"] == "declined"
    assert row(app)["profiles"] == []
    if answers == [False]:
        assert servers[2].transports == []  # no contact before the first OK


def test_a_changed_host_key_is_said_so_and_needs_approval(app, servers):
    pki, mysql, bastion, key = servers
    profile_id = add_profile(app, ssh_body(app, servers))
    replacement = FakeSSH(lambda d: ("127.0.0.1", mysql.port), public_key=bastion.public_key)
    use(app, profile_id)
    body = ssh_body(app, servers, profile_id=profile_id)
    body["ssh"]["port"] = replacement.port
    app.box.shown.clear()
    app.box.answers = [True, False]
    assert app.decide("/desktop/access-save", body)["status"] == "declined"
    assert "KEY HAS CHANGED" in app.box.shown[-1] and "Before:" in app.box.shown[-1]
    assert row(app)["profiles"][0]["ssh"]["port"] == bastion.port
    replacement.close()


@pytest.mark.parametrize("change", [
    {"ssh": {"key_path": r"\\fileserver\share\key"}},
    {"ssh": {"host": "bastion;rm"}},
    {"client_cert_path": "relative.crt", "client_key_path": "relative.key"},
    {"auth": "aws_iam", "aws_region": "eu-west-1", "username": "a&b"},
    {"auth": "kerberos"},
])
def test_bad_profile_settings_are_refused_before_any_box(app, servers, change):
    body = ssh_body(app, servers)
    body["ssh"].update(change.pop("ssh", {}))
    body.update(change)
    assert app.post("/desktop/access-save", body).status_code == 400
    assert app.box.shown == [] and servers[2].transports == []


def test_an_unreachable_bastion_gives_one_generic_code(app, servers):
    body = ssh_body(app, servers)
    body["ssh"]["port"] = 1
    outcome = app.decide("/desktop/access-save", body)
    assert outcome == {**outcome, "status": "failed", "error_code": "ssh_host_check_failed"}


def test_ssh_password_is_asked_for_and_never_written_or_returned(app, servers):
    profile_id = add_profile(app, ssh_body(app, servers, method="password"))
    use(app, profile_id)
    assert run_test(app)["result"]["code"] == "ssh_secret_required"
    assert app.post("/desktop/access-secret", {
        "target_id": app.target, "profile_id": profile_id, "ssh": SSH_PASSWORD}).status_code == 200
    assert run_test(app)["result"]["ok"]
    assert row(app)["profiles"][0]["typed"] == ["ssh"]
    listed = app.post("/desktop/connections").text
    files = "".join(path.read_text(errors="replace") for path in app.data.glob("*.json"))
    for secret in (SSH_PASSWORD, PASSWORD):
        assert secret not in listed and secret not in files
    assert app.vault.entries == {}


def test_a_saved_login_belongs_to_one_profile(app, servers):
    profile_id = add_profile(app, ssh_body(app, servers))
    assert app.save_login(app.target).status_code == 200
    assert row(app)["saved_login"] == "saved"
    use(app, profile_id)
    assert row(app)["saved_login"] == "unusable"
    refused = app.post("/desktop/test", {"target_id": app.target, "saved_login": True})
    assert refused.json()["error_code"] == "saved_login_unavailable"
    assert app.save_login(app.target).status_code == 200
    assert app.post("/desktop/test", {"target_id": app.target, "saved_login": True}).json()["result"]["ok"]
    # Deleting the profile deletes its login; the active one cannot be deleted.
    body = {"target_id": app.target, "profile_id": profile_id}
    assert app.post("/desktop/access-delete", body).json()["error_code"] == "profile_in_use"
    use(app, "")
    assert app.post("/desktop/access-delete", body).status_code == 200
    assert app.vault.entries == {} and row(app)["profiles"] == []


def test_removing_a_connection_leaves_no_login_secret_or_profile(app, servers):
    first = add_profile(app, ssh_body(app, servers))
    add_profile(app, ssh_body(app, servers, name="Second"))
    use(app, first)
    assert app.save_login(app.target).status_code == 200
    assert app.decide("/desktop/remove", {"target_id": app.target})["status"] == "approved"
    assert app.vault.entries == {} and app.desktop.runtime.access == {}
    assert app.desktop.runtime.access_secrets == {}
    assert json.loads(access_path(app.data / "connector-targets.json").read_text())["targets"] == {}


def test_editing_the_server_moves_the_profiles_and_says_so(app, servers):
    profile_id = add_profile(app, ssh_body(app, servers))
    use(app, profile_id)
    app.box.shown.clear()
    outcome = app.decide("/desktop/edit", {
        "target_id": app.target, "display_name": "Reporting", "host": DB_HOST,
        "port": servers[1].port + 1, "trust": "bundle"})
    assert outcome["status"] == "approved", outcome
    assert "move to the new server" in app.box.shown[0] and "Bastion (in use)" in app.box.shown[0]
    app.target = outcome["target_id"]
    assert row(app)["active_profile"] == profile_id


def test_a_browser_session_cannot_reach_the_profile_routes(app, servers):
    for path in ("access-save", "access-use", "access-delete", "access-secret", "agent-keys"):
        assert app.post("/desktop/" + path, ssh_body(app, servers), origin="http://evil.example").status_code == 401
        assert app.post("/desktop/" + path, ssh_body(app, servers), token="wrong" * 10).status_code == 401
    assert app.box.shown == []


def teardown_module():
    ssh_tunnel.close_all()
