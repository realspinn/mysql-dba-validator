"""What the desktop application keeps about a saved company connection, beyond the
connector's approved-target registry.

Two separate stores:

* ``ProfileStore``: a small JSON file beside the registry with settings that are not
  secret (environment label, MySQL username, default database, timeout, last test
  result). The registry itself is unchanged, so the Console and older versions still
  read it.
* A credential store: a MySQL login the DBA chose to save, in Windows Credential
  Manager. Nothing is saved unless they ask. On other systems there is no store and
  the password is entered for each use.

Windows protects a saved login from other Windows users, not from programs running
as the same user: those can read it.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

PROFILE_KIND = "mysql-dba-validator/company-profiles"
PROFILE_SCHEMA_VERSION = 1
MAX_PROFILE_BYTES = 512 * 1024
CREDENTIAL_PREFIX = "MySQLDBAValidator/company/"
# CRED_MAX_CREDENTIAL_BLOB_SIZE: 5 * 512 bytes.
MAX_CREDENTIAL_BYTES = 2560

DEFAULT_TIMEOUT_SECONDS = 3
MIN_TIMEOUT_SECONDS = 3
MAX_TIMEOUT_SECONDS = 30
ENVIRONMENTS = ("", "Development", "Test", "Staging", "Production")


class CredentialStoreError(Exception):
    """The message is a stable error code, never secret material."""


def credential_name(registry_path: str | os.PathLike[str], target_id: str) -> str:
    """One entry per connection and registry file: another registry that happens to use
    the same id never reads or removes this one."""
    scope = hashlib.sha256(os.path.normcase(os.path.abspath(registry_path)).encode("utf-8")).hexdigest()[:16]
    return f"{CREDENTIAL_PREFIX}{scope}/{target_id}"


class UnavailableCredentialStore:
    available = False

    def get(self, name: str) -> dict | None:
        return None

    def set(self, name: str, entry: dict) -> None:
        raise CredentialStoreError("secure_store_unavailable")

    def delete(self, name: str) -> None:
        return None


class WindowsCredentialStore:
    """Generic credentials in Windows Credential Manager, for this user on this computer."""

    available = True
    _GENERIC = 1
    _PERSIST_LOCAL_MACHINE = 2
    _NOT_FOUND = 1168

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class Credential(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
            ]

        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        pointer = ctypes.POINTER(Credential)
        advapi.CredWriteW.argtypes = [pointer, wintypes.DWORD]
        advapi.CredWriteW.restype = wintypes.BOOL
        advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(pointer)]
        advapi.CredReadW.restype = wintypes.BOOL
        advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        advapi.CredDeleteW.restype = wintypes.BOOL
        advapi.CredFree.argtypes = [ctypes.c_void_p]
        advapi.CredFree.restype = None
        self._ctypes, self._advapi, self._Credential, self._pointer = ctypes, advapi, Credential, pointer

    def get(self, name: str) -> dict | None:
        """The saved entry, or None when there is none. A damaged or unreadable entry
        raises, so that it is never mistaken for "nothing saved"."""
        ctypes = self._ctypes
        found = self._pointer()
        if not self._advapi.CredReadW(name, self._GENERIC, 0, ctypes.byref(found)):
            if ctypes.get_last_error() == self._NOT_FOUND:
                return None
            raise CredentialStoreError("saved_login_unavailable")
        try:
            blob = ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize)
        finally:
            self._advapi.CredFree(found)
        try:
            entry = json.loads(blob.decode("utf-8"))
        except ValueError:
            raise CredentialStoreError("saved_login_unavailable") from None
        if not isinstance(entry, dict):
            raise CredentialStoreError("saved_login_unavailable")
        return entry

    def set(self, name: str, entry: dict) -> None:
        ctypes = self._ctypes
        blob = encode_entry(entry)
        buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        credential = self._Credential(
            Type=self._GENERIC, TargetName=name, CredentialBlobSize=len(blob),
            CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
            Persist=self._PERSIST_LOCAL_MACHINE, UserName="MySQL login")
        try:
            if not self._advapi.CredWriteW(ctypes.byref(credential), 0):
                raise CredentialStoreError("secure_store_write_failed")
        finally:
            ctypes.memset(buffer, 0, len(blob))

    def delete(self, name: str) -> None:
        if not self._advapi.CredDeleteW(name, self._GENERIC, 0):
            if self._ctypes.get_last_error() != self._NOT_FOUND:
                raise CredentialStoreError("secure_store_delete_failed")


def encode_entry(entry: dict) -> bytes:
    blob = json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(blob) > MAX_CREDENTIAL_BYTES:
        raise CredentialStoreError("saved_login_too_long")
    return blob


def default_credential_store():
    if os.name != "nt":
        return UnavailableCredentialStore()
    try:
        return WindowsCredentialStore()
    except (OSError, AttributeError):
        return UnavailableCredentialStore()


class ProfileStore:
    """Non-secret settings per target id. An unreadable file is reported and left as it
    is: defaults are used and nothing is saved over it."""

    FIELDS = ("environment", "username", "database", "connect_timeout", "last_test", "default")

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.readable = True
        self.profiles: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self.path.stat().st_size > MAX_PROFILE_BYTES:
                raise ValueError("too large")
            document = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(document, dict) or document.get("kind") != PROFILE_KIND
                    or document.get("schema_version") != PROFILE_SCHEMA_VERSION
                    or not isinstance(document.get("profiles"), dict)):
                raise ValueError("not a profile file")
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self.readable = False
            return
        for target_id, record in document["profiles"].items():
            if isinstance(record, dict):
                self.profiles[target_id] = {key: record[key] for key in self.FIELDS if key in record}

    def get(self, target_id: str) -> dict:
        record = self.profiles.get(target_id, {})
        timeout = record.get("connect_timeout")
        if type(timeout) is not int or not MIN_TIMEOUT_SECONDS <= timeout <= MAX_TIMEOUT_SECONDS:
            timeout = DEFAULT_TIMEOUT_SECONDS
        environment = record.get("environment")
        return {
            "environment": environment if environment in ENVIRONMENTS else "",
            "username": record["username"] if isinstance(record.get("username"), str) else "",
            "database": record["database"] if isinstance(record.get("database"), str) else "",
            "connect_timeout": timeout,
            "last_test": record["last_test"] if isinstance(record.get("last_test"), dict) else None,
            "default": record.get("default") is True,
        }

    def update(self, target_id: str, **changes) -> None:
        record = {**self.profiles.get(target_id, {}), **changes}
        self._save({**self.profiles, target_id: record})

    def set_default(self, target_id: str) -> None:
        """The connection the application starts with; an empty id means none (Local)."""
        profiles = {key: {**record, "default": False} for key, record in self.profiles.items()}
        if target_id:
            profiles[target_id] = {**profiles.get(target_id, {}), "default": True}
        self._save(profiles)

    def remove(self, target_id: str) -> None:
        if target_id in self.profiles:
            self._save({key: value for key, value in self.profiles.items() if key != target_id})

    def _save(self, profiles: dict[str, dict]) -> None:
        if not self.readable:
            raise CredentialStoreError("profiles_unreadable")
        document = {"kind": PROFILE_KIND, "schema_version": PROFILE_SCHEMA_VERSION, "profiles": profiles}
        payload = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
        temp_name = None
        try:
            if len(payload) > MAX_PROFILE_BYTES:
                raise OSError("too large")
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".company-profiles-", suffix=".tmp", dir=str(self.path.parent))
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
            temp_name = None
        except OSError:
            raise CredentialStoreError("profiles_write_failed") from None
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
        self.profiles = profiles
