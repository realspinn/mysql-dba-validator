"""Connection profiles: how an approved target is reached and how the login is proved.

The target registry says which database may be used and is not changed by this file.
A profile adds a network path (direct or SSH), an authentication method and an optional
client certificate. A target with no active profile connects as it always has: directly,
with a MySQL username and password.

The file holds no passwords, passphrases, tokens or key contents, only paths, names and
public SSH host keys. It is read strictly: a file that cannot be understood stops every
company connection, because falling back to a direct connection would ignore the method
the DBA chose.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

ACCESS_KIND = "mysql-dba-validator/connector-access-profiles"
ACCESS_SCHEMA_VERSION = 1
MAX_ACCESS_BYTES = 1024 * 1024
MAX_PROFILES_PER_TARGET = 8

TRANSPORTS = ("direct", "ssh")
AUTH_PASSWORD = "password"
AUTH_AWS_IAM = "aws_iam"
AUTH_AZURE_ENTRA = "azure_entra"
AUTH_METHODS = (AUTH_PASSWORD, AUTH_AWS_IAM, AUTH_AZURE_ENTRA)
SSH_METHODS = ("key", "agent", "password")
HOST_KEY_TYPES = ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
                  "ecdsa-sha2-nistp521")

PROFILE_ID_RE = re.compile(r"^p-[0-9a-f]{8}$")
# Full-match allowlists. The AWS values become command line arguments (and the CLI may be a
# .cmd file, which cmd.exe reads), so nothing a shell could interpret is accepted.
AWS_REGION_RE = re.compile(r"[a-z]{2}(-[a-z]+){1,2}-[0-9]")
AWS_PROFILE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]{0,63}")
AWS_USERNAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]{0,31}")
_SSH_USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@\\$-]{0,127}")
_SSH_HOST_RE = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9_.-]{0,251}[A-Za-z0-9_])?")
_AGENT_FINGERPRINT_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/](?![\\/])")
_DRIVE_REMOTE = 4


class AccessError(ValueError):
    """The message is a stable error code, never secret material."""


def check_local_path(value: Any, *, check_drive: bool = True) -> str:
    """An absolute path on a local disk. Refused by its spelling before any file system
    call: opening \\\\server\\share would send the Windows user's credentials to it."""
    if not isinstance(value, str) or not value or len(value) > 1024 or any(ord(c) < 32 for c in value):
        raise AccessError("invalid_file_path")
    if os.name == "nt":
        if not _DRIVE_PATH_RE.match(value) or ":" in value[2:]:
            raise AccessError("invalid_file_path")
        if check_drive:
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(value[0] + ":\\") == _DRIVE_REMOTE:
                raise AccessError("network_file_path")
    elif not value.startswith("/") or value.startswith("//"):
        raise AccessError("invalid_file_path")
    return value


def fingerprint(key_blob_base64: str) -> str:
    """The SHA-256 fingerprint as OpenSSH prints it."""
    digest = hashlib.sha256(base64.b64decode(key_blob_base64)).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


@dataclass(frozen=True)
class SshSettings:
    host: str
    port: int
    user: str
    method: str
    key_path: str | None = None
    cert_path: str | None = None
    agent_fingerprint: str | None = None
    host_key_type: str = ""
    host_key: str = ""  # base64 of the public key blob
    addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class Profile:
    profile_id: str
    name: str
    username: str = ""
    transport: str = "direct"
    auth: str = AUTH_PASSWORD
    ssh: SshSettings | None = None
    client_cert_path: str | None = None
    client_key_path: str | None = None
    aws_region: str | None = None
    aws_profile: str | None = None
    timeout: int | None = None


@dataclass(frozen=True)
class TargetAccess:
    """The profiles of one target, bound to the destination they were set up for."""
    host: str
    port: int
    active: str | None
    profiles: dict[str, Profile]


def secret_binding(target_id: str, host: str, port: int, profile: Profile) -> str:
    """Secrets typed by the user belong to exactly this destination and these settings."""
    document = json.dumps([target_id, host, port, asdict(profile)], sort_keys=True)
    return hashlib.sha256(document.encode("utf-8")).hexdigest()


def _text(value: Any, limit: int, code: str = "invalid_profile") -> str:
    if (not isinstance(value, str) or len(value) > limit
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise AccessError(code)
    return value


def _port(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise AccessError("invalid_profile")
    return value


def validate_ssh(ssh: SshSettings, *, approved: bool = True, check_drive: bool = True) -> SshSettings:
    host = _text(ssh.host, 253)
    if not _SSH_HOST_RE.fullmatch(host):
        raise AccessError("invalid_ssh_host")
    _port(ssh.port)
    if not isinstance(ssh.user, str) or not _SSH_USER_RE.fullmatch(ssh.user):
        raise AccessError("invalid_ssh_user")
    if ssh.method not in SSH_METHODS:
        raise AccessError("invalid_profile")
    if ssh.method == "key":
        check_local_path(ssh.key_path, check_drive=check_drive)
        if ssh.cert_path is not None:
            check_local_path(ssh.cert_path, check_drive=check_drive)
    elif ssh.key_path is not None or ssh.cert_path is not None:
        raise AccessError("invalid_profile")
    if ssh.method == "agent":
        if not isinstance(ssh.agent_fingerprint, str) or not _AGENT_FINGERPRINT_RE.fullmatch(ssh.agent_fingerprint):
            raise AccessError("invalid_agent_fingerprint")
    elif ssh.agent_fingerprint is not None:
        raise AccessError("invalid_profile")
    if approved:
        if ssh.host_key_type not in HOST_KEY_TYPES or not ssh.addresses:
            raise AccessError("ssh_not_approved")
        try:
            base64.b64decode(ssh.host_key, validate=True)
            for address in ssh.addresses:
                if not isinstance(address, str):
                    raise TypeError
                ipaddress.ip_address(address)
        except (binascii.Error, ValueError, TypeError):
            raise AccessError("ssh_not_approved") from None
        if not ssh.host_key:
            raise AccessError("ssh_not_approved")
    return ssh


def validate_profile(profile: Profile, *, approved: bool = True, check_drive: bool = True) -> Profile:
    if not PROFILE_ID_RE.fullmatch(profile.profile_id or ""):
        raise AccessError("invalid_profile")
    if not _text(profile.name, 64).strip():
        raise AccessError("invalid_profile_name")
    _text(profile.username, 128)
    if profile.transport not in TRANSPORTS or profile.auth not in AUTH_METHODS:
        raise AccessError("invalid_profile")
    if (profile.transport == "ssh") != (profile.ssh is not None):
        raise AccessError("invalid_profile")
    if profile.ssh is not None:
        validate_ssh(profile.ssh, approved=approved, check_drive=check_drive)
    if (profile.client_cert_path is None) != (profile.client_key_path is None):
        raise AccessError("client_certificate_and_key_required")
    for path in (profile.client_cert_path, profile.client_key_path):
        if path is not None:
            check_local_path(path, check_drive=check_drive)
    if profile.auth == AUTH_AWS_IAM:
        if not isinstance(profile.aws_region, str) or not AWS_REGION_RE.fullmatch(profile.aws_region):
            raise AccessError("invalid_aws_region")
        if profile.aws_profile is not None and not AWS_PROFILE_RE.fullmatch(profile.aws_profile):
            raise AccessError("invalid_aws_profile")
        if not AWS_USERNAME_RE.fullmatch(profile.username):
            raise AccessError("invalid_aws_username")
    elif profile.aws_region is not None or profile.aws_profile is not None:
        raise AccessError("invalid_profile")
    if profile.auth != AUTH_PASSWORD and not profile.username.strip():
        raise AccessError("profile_username_required")
    if profile.timeout is not None and (type(profile.timeout) is not int or not 3 <= profile.timeout <= 30):
        raise AccessError("invalid_profile")
    return profile


def _record(kind: type, value: Any) -> Any:
    if not isinstance(value, dict) or set(value) - {f.name for f in fields(kind)}:
        raise AccessError("invalid_access_file")
    return kind(**value)


def _target_access(value: Any) -> TargetAccess:
    if not isinstance(value, dict) or set(value) != {"host", "port", "active", "profiles"}:
        raise AccessError("invalid_access_file")
    records = value["profiles"]
    if not isinstance(records, dict) or len(records) > MAX_PROFILES_PER_TARGET:
        raise AccessError("invalid_access_file")
    profiles = {}
    for profile_id, record in records.items():
        profile = _record(Profile, record)
        if profile.ssh is not None:
            ssh = _record(SshSettings, profile.ssh)
            if not isinstance(ssh.addresses, list):
                raise AccessError("invalid_access_file")
            profile = replace(profile, ssh=replace(ssh, addresses=tuple(ssh.addresses)))
        if profile.profile_id != profile_id:
            raise AccessError("invalid_access_file")
        # Everything is checked here except the kind of drive, which is checked before a file
        # is opened: a drive that is away today must not make the whole file unreadable.
        profiles[profile_id] = validate_profile(profile, check_drive=False)
    active = value["active"]
    if active is not None and active not in profiles:
        raise AccessError("invalid_access_file")
    return TargetAccess(host=_text(value["host"], 255), port=_port(value["port"]),
                        active=active, profiles=profiles)


def access_path(registry_path: str | os.PathLike[str]) -> Path:
    path = Path(registry_path)
    return path.with_name(path.stem + ".access.json")


class AccessStore:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)

    def load(self) -> dict[str, TargetAccess]:
        try:
            if self.path.stat().st_size > MAX_ACCESS_BYTES:
                raise AccessError("invalid_access_file")
            document = json.loads(self.path.read_bytes().decode("utf-8"))
            if (not isinstance(document, dict) or set(document) != {"kind", "schema_version", "targets"}
                    or document["kind"] != ACCESS_KIND or document["schema_version"] != ACCESS_SCHEMA_VERSION
                    or not isinstance(document["targets"], dict)):
                raise AccessError("invalid_access_file")
            return {key: _target_access(value) for key, value in document["targets"].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError) as exc:
            raise AccessError("invalid_access_file") from exc

    def save(self, targets: dict[str, TargetAccess]) -> None:
        document = {"kind": ACCESS_KIND, "schema_version": ACCESS_SCHEMA_VERSION,
                    "targets": {key: asdict(value) for key, value in targets.items()}}
        payload = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
        if len(payload) > MAX_ACCESS_BYTES:
            raise AccessError("access_file_too_large")
        temp_name = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".connector-access-", suffix=".tmp", dir=str(self.path.parent))
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
            temp_name = None
        except OSError as exc:
            raise AccessError("access_write_failed") from exc
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
