"""The company connector inside the Windows desktop window's engine.

The window already sends every request to this process with the run's token, so the
connector needs no port, process or pairing code of its own here: requests under
/api/connector/ go to the same connector application the Console runs, with the same
origin check, session scope, approved targets, DNS pinning, TLS and read-only session.

What the Console's window did, a native Windows confirmation box does: the page can
only ask to add, change or remove a target, and only a click in that box does it. The
page never receives an approval code and cannot click the box.

The desktop application also keeps settings per connection and, only when the DBA asks,
a saved MySQL login in Windows Credential Manager (release/company_profiles.py). A saved
login is filled in here, after the origin, session and approved target are checked. It
is bound to the host, port and certificate trust it was saved for, and no route returns
its password. The connector itself stays as it was: it receives a login per request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Callable

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from connector.launcher import MAX_BROWSER_SESSION_TTL_SECONDS, TLS_CA_ENV_VAR, resolve_registry_path, validate_tls_ca
from connector.policy import console_text, parse_tls_policy
from connector.registry_store import RegistryError, TargetRegistryStore, lock_registry
from connector.server import (
    MAX_COMPANY_PASSWORD_LENGTH,
    MAX_TARGET_REQUEST_PAYLOAD_BYTES,
    CompanyTargetOperationError,
    ConnectorRuntime,
    TargetRequestBody,
    create_app,
)
from release.company_profiles import (
    DEFAULT_TIMEOUT_SECONDS,
    ENVIRONMENTS,
    MAX_TIMEOUT_SECONDS,
    MIN_TIMEOUT_SECONDS,
    CredentialStoreError,
    ProfileStore,
    credential_name,
    default_credential_store,
)

PREFIX = "/api/connector"
# Console-only ways in: here the confirmation box replaces both codes.
REFUSED = frozenset({"/pair", "/company/target-requests", "/company/target-requests/confirm"})
MAX_SHOWN_ADDRESSES = 8
MAX_SHOWN_LINE = 100
SHOWN_WIDTH = 60
MAX_SHOWN_TRUST_LINES = 7
MAX_KEPT_DECISIONS = 20
# The only requests a saved login is filled into.
SAVED_LOGIN_PATHS = re.compile(
    r"^/company/targets/([^/]+)/(?:databases|validate|consequence-map|observed-performance|lock-waits)$")
MAX_DATABASE_NAME_LENGTH = 64

logger = logging.getLogger("connector.desktop")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileBody(_Strict):
    target_id: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(..., min_length=1, max_length=256)
    environment: str = Field(default="", max_length=32)
    username: str = Field(default="", max_length=128)
    database: str = Field(default="", max_length=MAX_DATABASE_NAME_LENGTH)
    connect_timeout: int = Field(default=DEFAULT_TIMEOUT_SECONDS, strict=True,
                                 ge=MIN_TIMEOUT_SECONDS, le=MAX_TIMEOUT_SECONDS)


class CredentialBody(_Strict):
    target_id: str = Field(..., min_length=1, max_length=128)
    username: str = Field(..., min_length=1, max_length=128)
    password: SecretStr


class DestinationBody(_Strict):
    """A new host, port or certificate trust for a saved connection."""
    target_id: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(..., min_length=1, max_length=256)
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(..., ge=1, le=65535, strict=True)
    trust: str = Field(..., max_length=16)
    ca_pem: str | None = Field(default=None, max_length=256 * 1024)


def _printable(value: str) -> bool:
    return all(ord(ch) >= 32 and ord(ch) != 127 for ch in value)


def native_confirm(title: str, text: str) -> bool:
    """True only when the user clicks OK. Cancel has the focus, so a key pressed while
    typing in the app when the box appears does not approve anything."""
    if os.name != "nt":
        return False
    import ctypes

    # MB_OKCANCEL | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST
    flags = 0x1 | 0x30 | 0x100 | 0x10000 | 0x40000
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags) == 1  # IDOK


def _shown(value: object) -> str:
    text = console_text(value)
    return text if len(text) <= MAX_SHOWN_LINE else text[:MAX_SHOWN_LINE - 3] + "..."


def _whole(label: str, value: object) -> str:
    """All of a value the user decides on, wrapped and never cut: the end of a host
    name says whose server it is."""
    text = console_text(value)
    return label + "\n    ".join(text[i:i + SHOWN_WIDTH] for i in range(0, len(text), SHOWN_WIDTH))


class DesktopConnector:
    """ASGI application: the connector under PREFIX, everything else to the web app."""

    def __init__(self, web_app, *, origin: str, environ=None,
                 confirm: Callable[[str, str], bool] = native_confirm, credentials=None):
        self.web_app = web_app
        self.origin = origin
        self.confirm = confirm
        self.environ = os.environ if environ is None else environ
        self.runtime: ConnectorRuntime | None = None
        self.app = None
        self.unavailable = ""
        self._lock_file = None
        self._session: str | None = None
        self._dialog = threading.Lock()  # one confirmation box at a time
        self._decisions: dict[str, dict] = {}
        self.credentials = default_credential_store() if credentials is None else credentials
        self.profiles: ProfileStore | None = None
        self.registry_path: Path | None = None
        # Held across "check the target, change its login or settings", so that nothing
        # is saved for a connection that is being removed.
        self._change = threading.RLock()
        self._testing = threading.Lock()
        self._revisions: dict[str, int] = {}  # settings and login changes, per connection
        self._start()

    def _start(self) -> None:
        """A problem disables the company connector only, and leaves the registry as it
        is: the rest of the app works and nothing is ever saved over it."""
        try:
            path = resolve_registry_path(None, self.environ)
            self._lock_file = lock_registry(path)
            if self._lock_file is None:
                self.unavailable = "connector_in_use"
                return
            raw_ca = self.environ.get(TLS_CA_ENV_VAR)
            ca_path = validate_tls_ca(raw_ca) if raw_ca else None
            runtime = ConnectorRuntime(
                allowed_origins=[self.origin], session_ttl_seconds=MAX_BROWSER_SESSION_TTL_SECONDS,
                company_tls_ca_path=ca_path, registry_store=TargetRegistryStore(path))
            runtime.load_registry()
            self.registry_path = Path(path)
            # One settings file per registry, as each registry has its own lock.
            self.profiles = ProfileStore(self.registry_path.with_name(
                "company-profiles.json" if self.registry_path.name == "connector-targets.json"
                else self.registry_path.stem + ".company-profiles.json"))
            for target_id in runtime.company_targets.targets:
                runtime.connect_timeouts[target_id] = self.profiles.get(target_id)["connect_timeout"]
        except RegistryError as error:
            logger.error("company connector disabled: target registry (%s)", error)
            self.unavailable = "target_registry_unavailable"
        except ValueError as error:
            logger.error("company connector disabled: %s (%s)", TLS_CA_ENV_VAR, error)
            self.unavailable = "tls_ca_invalid"
        except OSError as error:
            logger.error("company connector disabled: data folder (%s)", type(error).__name__)
            self.unavailable = "target_registry_unavailable"
        else:
            # The connector asks its operator through this; here the box asks instead.
            runtime.approval_notifier = lambda _text: None
            self.runtime = runtime
            self.app = create_app(runtime=runtime)
            # A connection removed in the Console leaves its saved login behind.
            for target_id in runtime.deleted_target_ids:
                self._forget(target_id, quietly=True)

    def close(self) -> None:
        if self.runtime is not None:
            # A confirmation can still be running on its thread. Shutting down empties the
            # targets in memory, so nothing may be saved over the file from here on.
            with self.runtime.lock:
                self.runtime.registry_store = None
                self.runtime.shutdown()
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith(PREFIX + "/"):
            await self.web_app(scope, receive, send)
            return
        path = path[len(PREFIX):]
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            if len(body) > MAX_TARGET_REQUEST_PAYLOAD_BYTES:
                await self._answer(send, 413, {"status": "error", "error_code": "request_too_large"})
                return
            if not message.get("more_body"):
                break

        headers = {name.decode("latin-1"): value.decode("latin-1") for name, value in scope["headers"]}
        if self.runtime is None:
            await self._answer(send, 503, {"status": "error", "error_code": self.unavailable})
        elif path in REFUSED:
            await self._answer(send, 404, {"status": "error", "error_code": "not_found"})
        elif path.startswith("/desktop/"):
            status, payload = await run_in_threadpool(
                self._desktop, scope["method"], path, headers, bytes(body))
            await self._answer(send, status, payload)
        else:
            scope = dict(scope, path=path, raw_path=path.encode("utf-8"))
            body = bytes(body)
            if b"saved_login" in body:
                refused, body = await run_in_threadpool(self._fill_saved_login, scope["method"], path, headers, body)
                if refused is not None:
                    await self._answer(send, refused[0], {"status": "error", "error_code": refused[1]})
                    return
                scope["headers"] = [(name, value) for name, value in scope["headers"] if name != b"content-length"]
                scope["headers"].append((b"content-length", str(len(body)).encode("ascii")))
            await self._forward(scope, body, send)

    async def _forward(self, scope, body: bytes, send) -> None:
        """Run the connector on a worker thread: its handlers do DNS and MySQL work
        directly, which must not stall the engine's event loop."""
        messages: list[dict] = []

        async def run():
            pending = [{"type": "http.request", "body": body, "more_body": False}]

            async def buffered_receive():
                return pending.pop() if pending else {"type": "http.disconnect"}

            async def collect(message):
                messages.append(message)

            await self.app(scope, buffered_receive, collect)

        await run_in_threadpool(asyncio.run, run())
        for message in messages:
            if message["type"] == "http.response.start":
                message = dict(message, headers=[*message.get("headers", []), (b"cache-control", b"no-store")])
            await send(message)

    @staticmethod
    async def _answer(send, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(data)).encode("ascii")),
            (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": data})

    # ------------------------------------------------------------------ saved logins

    def _credential_name(self, target_id: str) -> str:
        return credential_name(self.registry_path, target_id)

    def _changed(self, target_id: str) -> None:
        self._revisions[target_id] = self._revisions.get(target_id, 0) + 1

    def _forget(self, target_id: str, *, quietly: bool = False) -> bool:
        self._changed(target_id)
        try:
            self.credentials.delete(self._credential_name(target_id))
        except CredentialStoreError as error:
            if not quietly:
                raise
            logger.warning("saved login not removed (%s)", error)
            return False
        return True

    def _saved_login(self, target_id: str) -> tuple[str, str]:
        """The login saved for exactly this approved destination, else an error."""
        target = self.runtime.get_company_target(target_id)
        if target is None or not self.runtime.is_company_target_approved(target_id):
            raise CompanyTargetOperationError("company_target_not_approved", 409)
        entry = self.credentials.get(self._credential_name(target_id))
        if entry is None:
            raise CompanyTargetOperationError("saved_login_unavailable", 409)
        if (entry.get("host"), entry.get("port"), entry.get("tls_policy")) != (
                target.host, target.port, target.tls_policy):
            raise CompanyTargetOperationError("saved_login_unavailable", 409)
        username, password = entry.get("username"), entry.get("password")
        if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
            raise CompanyTargetOperationError("saved_login_unavailable", 409)
        return username, password

    def _fill_saved_login(self, method: str, path: str, headers: dict, body: bytes):
        """(None, body) with the saved login in place of "saved_login": true, or
        ((status, code), body). A body without that field is returned unchanged."""
        try:
            data = json.loads(body)
        except ValueError:
            return None, body  # the connector refuses it
        if not isinstance(data, dict) or "saved_login" not in data:
            return None, body
        match = SAVED_LOGIN_PATHS.match(path)
        if (method != "POST" or not match or data.pop("saved_login") is not True
                or "username" in data or "password" in data):
            return (400, "invalid_request"), body
        token = headers.get("authorization", "").replace("Bearer ", "", 1).strip()
        if headers.get("origin") != self.origin:
            return (401, "invalid_origin"), body
        valid, reason = self.runtime.validate_session(token, self.origin)
        if not valid:
            return (401, reason or "invalid_session"), body
        try:
            data["username"], data["password"] = self._saved_login(match.group(1))
        except CredentialStoreError as error:
            return (409, str(error)), body
        except CompanyTargetOperationError as error:
            return (error.status_code, error.code), body
        # Not ASCII-escaped, which could push accepted SQL over the request size limit.
        try:
            return None, json.dumps(data, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:  # a lone surrogate: leave it escaped for the route to judge
            return None, json.dumps(data).encode("utf-8")

    # ------------------------------------------------------------------ saved connections

    def _target(self, target_id: str):
        target = self.runtime.get_company_target(target_id)
        if target is None:
            raise CompanyTargetOperationError("unknown_company_target", 404)
        return target

    def _connections(self) -> dict:
        rows = []
        for listed in self.runtime.list_company_targets(approved_only=False):
            target_id = listed["target_id"]
            target = self._target(target_id)
            profile = self.profiles.get(target_id)
            try:
                kind = parse_tls_policy(target.tls_policy)[0]
            except ValueError:
                kind = "unknown"
            try:
                entry = self.credentials.get(self._credential_name(target_id))
                saved = "none" if entry is None else "saved" if (
                    entry.get("host"), entry.get("port"), entry.get("tls_policy")
                ) == (target.host, target.port, target.tls_policy) else "unusable"
            except CredentialStoreError:
                saved = "unusable"
            rows.append({
                **listed, **profile, "trust": kind, "saved_login": saved,
                "addresses": list((target.dns_identity_snapshot or {}).get("addresses") or []),
                "approved_at": target.approved_at,
            })
        return {"status": "ok", "connections": rows, "secure_store": self.credentials.available,
                "settings_readable": self.profiles.readable, "configured_ca": bool(self.runtime.company_tls_ca_path)}

    def _save_profile(self, body: ProfileBody) -> dict:
        username, database = body.username.strip(), body.database.strip()
        if body.environment not in ENVIRONMENTS or not _printable(username) or not _printable(database):
            raise CompanyTargetOperationError("invalid_profile", 400)
        with self._change:
            target = self._target(body.target_id)
            before = self.profiles.get(body.target_id)
            if body.display_name.strip() != target.display_name:
                try:
                    self.runtime.rename_company_target(body.target_id, body.display_name)
                except ValueError as error:
                    if isinstance(error, CompanyTargetOperationError):
                        raise
                    raise CompanyTargetOperationError("invalid_company_target_name", 400) from None
            changes = {"environment": body.environment, "username": username, "database": database,
                       "connect_timeout": body.connect_timeout}
            if any(before[key] != changes[key] for key in ("username", "database", "connect_timeout")):
                changes["last_test"] = None
            login_dropped = False
            if before["username"] != username:
                # A saved password belongs to the username it was saved with.
                try:
                    entry = self.credentials.get(self._credential_name(body.target_id))
                except CredentialStoreError:
                    entry = {}
                if entry is not None and entry.get("username") != username:
                    self._forget(body.target_id)
                    login_dropped = True
            if any(before[key] != value for key, value in changes.items()):
                self._changed(body.target_id)
            self.profiles.update(body.target_id, **changes)
            self.runtime.connect_timeouts[body.target_id] = body.connect_timeout
        return {"status": "ok", "login_dropped": login_dropped}

    def _save_credential(self, body: CredentialBody) -> dict:
        username, password = body.username.strip(), body.password.get_secret_value()
        if not username or not _printable(username) or not 1 <= len(password) <= MAX_COMPANY_PASSWORD_LENGTH:
            raise CompanyTargetOperationError("invalid_profile", 400)
        with self._change:
            target = self._target(body.target_id)
            if not self.runtime.is_company_target_approved(body.target_id):
                raise CompanyTargetOperationError("company_target_not_approved", 409)
            name = self._credential_name(body.target_id)
            self._changed(body.target_id)
            self.credentials.set(name, {
                "username": username, "password": password,
                "host": target.host, "port": target.port, "tls_policy": target.tls_policy})
            try:
                self.profiles.update(body.target_id, username=username, last_test=None)
            except CredentialStoreError:
                self.credentials.delete(name)  # "not saved" must be true
                raise
        return {"status": "ok"}

    def _test(self, data: dict) -> dict:
        target_id = str(data.get("target_id", ""))
        revision = self._revisions.get(target_id, 0)
        if data.get("saved_login") is True and set(data) == {"target_id", "saved_login"}:
            username, password = self._saved_login(target_id)
        else:
            try:
                body = CredentialBody.model_validate(data)
            except ValidationError:
                raise CompanyTargetOperationError("invalid_request", 400) from None
            username, password = body.username.strip(), body.password.get_secret_value()
            if not username or not 1 <= len(password) <= MAX_COMPANY_PASSWORD_LENGTH:
                raise CompanyTargetOperationError("invalid_request", 400)
        self._target(target_id)
        # One at a time: repeated failed logins can lock a MySQL account.
        if not self._testing.acquire(blocking=False):
            raise CompanyTargetOperationError("test_already_running", 409)
        try:
            outcome = self.runtime.probe_company_target(target_id, username=username, password=password)
        finally:
            self._testing.release()
        record = {"at": int(time.time()), **outcome}
        with self._change:
            # A result for settings or a login that have since changed is shown, not kept.
            if self.runtime.get_company_target(target_id) is not None and self._revisions.get(target_id, 0) == revision:
                try:
                    self.profiles.update(target_id, last_test=record)
                except CredentialStoreError as error:
                    logger.warning("test result not saved (%s)", error)
        return {"status": "ok", "result": record}

    # ------------------------------------------------------------------ desktop routes

    def _desktop(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict]:
        def refuse(status: int, code: str) -> tuple[int, dict]:
            return status, {"status": "error", "error_code": code}

        if method != "POST" or headers.get("origin") != self.origin:
            return refuse(401, "invalid_origin")
        if "application/json" not in headers.get("content-type", "").lower():
            return refuse(415, "unsupported_media_type")
        try:
            data = json.loads(body)
        except ValueError:
            return refuse(400, "invalid_request")
        if not isinstance(data, dict):
            return refuse(400, "invalid_request")

        if path == "/desktop/session":
            return self._new_session()

        token = headers.get("authorization", "").replace("Bearer ", "", 1).strip()
        valid, reason = self.runtime.validate_session(token, self.origin)
        if not valid:
            return refuse(401, reason or "invalid_session")
        try:
            if path == "/desktop/targets":
                return 200, {"status": "ok", "targets": self.runtime.list_company_targets(approved_only=False)}
            if path == "/desktop/decision":
                decision = self._decisions.get(str(data.get("request_id", "")))
                if decision is None or decision["session"] != token:
                    return refuse(404, "target_request_not_found")
                return 200, {key: value for key, value in decision.items() if key != "session"}
            if path == "/desktop/add":
                return self._ask_to_add(token, TargetRequestBody.model_validate(data))
            if path == "/desktop/remove":
                return self._ask_to_remove(token, str(data.get("target_id", "")))
            if path == "/desktop/connections":
                return 200, self._connections()
            if path == "/desktop/profile":
                return 200, self._save_profile(ProfileBody.model_validate(data))
            if path == "/desktop/credential":
                return 200, self._save_credential(CredentialBody.model_validate(data))
            if path == "/desktop/forget-credential":
                with self._change:
                    target_id = self._target(str(data.get("target_id", ""))).target_id
                    self._forget(target_id)
                return 200, {"status": "ok"}
            if path == "/desktop/default":
                with self._change:
                    target_id = str(data.get("target_id", ""))
                    if target_id:
                        self._target(target_id)
                    self.profiles.set_default(target_id)
                return 200, {"status": "ok"}
            if path == "/desktop/test":
                return 200, self._test(data)
            if path == "/desktop/edit":
                return self._ask_to_edit(token, DestinationBody.model_validate(data))
        except ValidationError:
            return refuse(400, "invalid_target_request")
        except CompanyTargetOperationError as error:
            return refuse(error.status_code, error.code)
        except CredentialStoreError as error:
            return refuse(409, str(error))
        except RegistryError:
            return refuse(500, "target_registry_unavailable")
        return refuse(404, "not_found")

    def _new_session(self) -> tuple[int, dict]:
        """One browser-scoped session at a time. No route issues an operator session."""
        if self._session:
            self.runtime.unpair_session(self._session)
        code = self.runtime.issue_browser_pairing_token()
        self._session = self.runtime.create_session_for_pairing_token(code, self.origin)
        return 200, {
            "status": "paired", "session_token": self._session,
            "expires_in_seconds": self.runtime.session_ttl_seconds,
            "configured_ca": bool(self.runtime.company_tls_ca_path),
        }

    def _take_dialog(self) -> None:
        if self.runtime.is_approval_rate_limited():
            raise CompanyTargetOperationError("approval_rate_limited", 429)
        if not self._dialog.acquire(blocking=False):
            raise CompanyTargetOperationError("confirmation_already_open", 409)

    def _ask(self, token: str, request_id: str, title: str, text: str, act: Callable[[], str]) -> tuple[int, dict]:
        """Show the box on its own thread and record what came of it. Holds the slot."""
        while len(self._decisions) >= MAX_KEPT_DECISIONS:
            del self._decisions[next(iter(self._decisions))]
        decision = {"session": token, "status": "awaiting_approval", "request_id": request_id}
        self._decisions[request_id] = decision

        def run():
            try:
                if self.confirm(title, text):
                    target_id = act()
                    decision.update(status="approved", target_id=target_id)
                else:
                    with self.runtime.lock:
                        self.runtime.target_requests.pop(request_id, None)
                        # Counted like a wrong code, so a page cannot keep raising the box.
                        self.runtime.failed_approval_attempts.append(self.runtime._now())
                    decision.update(status="declined")
            except CompanyTargetOperationError as error:
                decision.update(status="failed", error_code=error.code)
            except RegistryError:
                decision.update(status="failed", error_code="target_registry_unavailable")
            except CredentialStoreError as error:
                decision.update(status="failed", error_code=str(error))
            except Exception as error:  # never leave the page waiting
                logger.error("confirmation failed: %s", type(error).__name__)
                decision.update(status="failed", error_code="request_failed")
            finally:
                self._dialog.release()

        threading.Thread(target=run, name="target-confirmation", daemon=True).start()
        return 200, {"status": "awaiting_approval", "request_id": request_id}

    def _ask_to_edit(self, token: str, body: DestinationBody) -> tuple[int, dict]:
        old = self._target(body.target_id)
        ca_pem = body.ca_pem
        if body.trust == "bundle" and ca_pem is None:
            # Keep the CA bundle this connection already trusts.
            try:
                kind, digest = parse_tls_policy(old.tls_policy)
                if kind != "bundle":
                    raise ValueError
                ca_pem = self.runtime._load_trust_bundle(digest).decode("ascii")
            except ValueError:
                raise CompanyTargetOperationError("invalid_ca_bundle", 400) from None
        request = TargetRequestBody(display_name=body.display_name, host=body.host, port=body.port,
                                    trust=body.trust, ca_pem=ca_pem)
        return self._ask_to_add(token, request, replaces=old)

    def _ask_to_add(self, token: str, body: TargetRequestBody, *, replaces=None) -> tuple[int, dict]:
        # The slot first: a new request replaces the session's previous one.
        self._take_dialog()
        try:
            request = self.runtime.create_target_request(
                token, body, replaces=replaces.target_id if replaces else None)
            if len(request.addresses) > MAX_SHOWN_ADDRESSES:
                self.runtime.target_requests.pop(request.request_id, None)
                raise CompanyTargetOperationError("too_many_addresses_to_confirm", 409)
            previous = []
            if request.reapproval:
                current = self.runtime.get_company_target(request.target_id)
                previous = list((current.dns_identity_snapshot or {}).get("addresses") or [])
            trust = self.runtime._trust_description(request.tls_policy, request.bundle).splitlines()
            lines = [
                "Change this saved company connection?" if replaces
                else "Allow the company connector to use this server?" if not request.reapproval
                else "Approve the new addresses of this server?",
                "",
                *([_whole("Now:   ", "%s port %s" % (replaces.host, replaces.port)),
                   "Its saved password, if any, is deleted.", "", "New:"] if replaces else []),
                _whole("Host:  ", request.host),
                "Port:  " + _shown(request.port),
                "Addresses:", *("    " + _shown(address) for address in request.addresses),
                *(["Approved before:", *("    " + _shown(a) for a in previous[:MAX_SHOWN_ADDRESSES])]
                  + (["    and %d more" % (len(previous) - MAX_SHOWN_ADDRESSES)] if len(previous) > MAX_SHOWN_ADDRESSES else [])
                  if request.reapproval else []),
                "Name:  " + _shown(request.display_name),
                "",
                "Certificates trusted:", *("    " + _shown(line.strip()) for line in trust[:MAX_SHOWN_TRUST_LINES]),
                "",
                "Click OK only if you asked for this and every line is what you expect.",
            ]
        except BaseException:
            self._dialog.release()
            raise
        def approve() -> str:
            with self._change:
                kept = self.profiles.get(replaces.target_id) if replaces else None
                target_id = self.runtime.confirm_target_request(token, request.request_id, request.code).target_id
                if request.reapproval:
                    self._changed(target_id)
                    try:
                        self.profiles.update(target_id, last_test=None)  # it was about the old addresses
                    except CredentialStoreError as error:
                        logger.warning("old test result not cleared (%s)", error)
                if replaces:
                    # The new destination is saved; the old login and settings go with the old one.
                    if not self._forget(replaces.target_id, quietly=True):
                        # Tried again at the next start, which deletes logins of retired ids.
                        self._decisions[request.request_id]["warning"] = "secure_store_delete_failed"
                    try:
                        self.profiles.update(target_id, **{**kept, "last_test": None})
                        self.profiles.remove(replaces.target_id)
                        self.runtime.connect_timeouts[target_id] = kept["connect_timeout"]
                    except CredentialStoreError as error:
                        logger.warning("connection settings not carried over (%s)", error)
            return target_id

        return self._ask(token, request.request_id, "Approve company connection", "\n".join(lines), approve)

    def _ask_to_remove(self, token: str, target_id: str) -> tuple[int, dict]:
        self._take_dialog()
        target = self.runtime.get_company_target(target_id)
        if target is None:
            self._dialog.release()
            raise CompanyTargetOperationError("unknown_company_target", 404)
        text = "\n".join([
            "Remove this saved company connection?", "",
            "Name:  " + _shown(target.display_name),
            _whole("Host:  ", target.host),
            "Port:  " + _shown(target.port),
        ])

        def remove() -> str:
            with self._change:
                self._target(target_id)  # still there: closing the app empties the list
                # The login first: if it cannot be deleted, the connection stays listed.
                self._forget(target_id)
                self.runtime.delete_company_target(target_id)
                try:
                    self.profiles.remove(target_id)
                except CredentialStoreError as error:
                    logger.warning("connection settings not removed (%s)", error)
            return target_id

        return self._ask(token, secrets.token_urlsafe(16), "Remove company connection", text, remove)
