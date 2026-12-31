from __future__ import annotations

import copy
import datetime
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pymysql
import pymysql.connections
from urllib.parse import urlsplit

from cryptography import x509

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from backend.analyzer import analyze_batch
from backend.db import enforce_read_only_session, mysql_errno, validate_database_identifier
from backend.db_evidence import (
    PLAN_NOT_ELIGIBLE,
    DatabaseEvidence,
    ReadOnlySessionLost,
    collect_statement_evidence,
    select_not_eligible_for_plan,
)
from backend.metadata import MetadataEvidence, collect_metadata
from backend.parser import parse_sql
from backend.risk_engine import score_statement

from connector import cloud_tokens, ssh_tunnel
from connector.access import (
    AUTH_PASSWORD,
    AccessError,
    AccessStore,
    Profile,
    TargetAccess,
    access_path,
    check_local_path,
    secret_binding,
    validate_profile,
)
from connector.policy import (
    TLS_POLICY_CONFIGURED,
    TLS_POLICY_SYSTEM,
    CompanyTarget,
    CompanyTargetRegistry,
    console_text,
    parse_tls_policy,
    validate_company_target,
    validate_display_name,
)
from connector.registry_store import (
    RegistryError,
    TargetRegistryStore,
)


CONNECTOR_VERSION = "0.1.0-stage1"
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
# The only Host names the connector answers. The connector binds to loopback, so a page
# reaching it under any other name (a DNS name rebound to 127.0.0.1) is refused with 400
# before a route runs. CORS and the Origin check do not stop that: a rebound page is
# same-origin with its own name and sends no Origin on a plain GET.
CONNECTOR_ALLOWED_HOSTS = ("127.0.0.1", "localhost")
MAX_PAYLOAD_BYTES = 4096
# Request-size contract for remote validation: the SQL limit matches the public API
# (64 KiB UTF-8). The body limit leaves room for JSON escaping of that SQL plus the
# per-request MySQL login; every other connector route keeps MAX_PAYLOAD_BYTES.
MAX_COMPANY_SQL_BYTES = 64 * 1024
MAX_COMPANY_VALIDATE_PAYLOAD_BYTES = 128 * 1024
MAX_COMPANY_PASSWORD_LENGTH = 512
PAIRING_TOKEN_BYTES = 32
SESSION_TOKEN_BYTES = 32
PAIRING_RATE_LIMIT_MAX_FAILURES = 5
PAIRING_RATE_LIMIT_WINDOW_SECONDS = 60.0
# Target requests made from the page and approved with a code shown only in the
# connector console. Requests live in memory only.
TARGET_REQUEST_TTL_SECONDS = 300
MAX_PENDING_TARGET_REQUESTS = 3
MAX_FAILED_CODES_PER_TARGET_REQUEST = 3
# Separate from pairing, so failed approvals can never lock pairing out (or the reverse).
APPROVAL_RATE_LIMIT_MAX_FAILURES = 5
APPROVAL_RATE_LIMIT_WINDOW_SECONDS = 60.0
APPROVAL_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
APPROVAL_CODE_LENGTH = 8
MAX_CA_BUNDLE_BYTES = 256 * 1024
# A CA bundle travels as a JSON string, so its newlines are escaped on the wire.
MAX_TARGET_REQUEST_PAYLOAD_BYTES = 320 * 1024
# No browser origin is trusted by default. Allowed origins must be configured
# explicitly (see connector/launcher.py and parse_allowed_origins); an empty list
# makes every origin-checked route fail closed.
DEFAULT_ALLOWED_ORIGINS: list[str] = []
ALLOWED_ORIGINS_ENV_VAR = "CONNECTOR_ALLOWED_ORIGINS"

# Session scopes.
# - "operator": full connector capability (target registration/approval/deletion,
#   evidence, discovery). Only issued programmatically; there is no HTTP route that
#   issues an operator pairing token.
# - "browser": issued by the connector launcher for the served validator page. It can
#   only use approved targets; it can never register, approve, or delete targets.
SESSION_SCOPE_OPERATOR = "operator"
SESSION_SCOPE_BROWSER = "browser"
SESSION_SCOPES = frozenset({SESSION_SCOPE_OPERATOR, SESSION_SCOPE_BROWSER})

# Exhaustive allowlist of (method, path pattern) a browser-scoped session may call.
# Anything not listed is denied for browser sessions (fail closed).
_TARGET_ID_SEGMENT = r"[^/]+"
BROWSER_SESSION_ALLOWED_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"^/health$")),
    ("POST", re.compile(r"^/unpair$")),
    ("GET", re.compile(r"^/company/targets$")),
    ("POST", re.compile(r"^/company/targets/" + _TARGET_ID_SEGMENT + r"/databases$")),
    ("POST", re.compile(r"^/company/targets/" + _TARGET_ID_SEGMENT + r"/validate$")),
    ("POST", re.compile(r"^/company/targets/" + _TARGET_ID_SEGMENT + r"/observed-performance$")),
    ("POST", re.compile(r"^/company/targets/" + _TARGET_ID_SEGMENT + r"/lock-waits$")),
    ("POST", re.compile(r"^/company/targets/" + _TARGET_ID_SEGMENT + r"/consequence-map$")),
    # A request only reaches the console; approval needs the code shown there.
    ("POST", re.compile(r"^/company/target-requests$")),
    ("POST", re.compile(r"^/company/target-requests/confirm$")),
)
TARGET_REQUEST_PATHS = frozenset({"/company/target-requests", "/company/target-requests/confirm"})


class CompanyTargetOperationError(ValueError):
    """Operator target-registry operation failure with a stable code and HTTP status."""

    def __init__(self, code: str, status_code: int):
        super().__init__(code)
        self.code = code
        self.status_code = status_code

_LOOPBACK_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# The Windows desktop window's origin: that exact name on the default port, no other
# "*.localhost". Pairing with the code from the operator console is still required.
_DESKTOP_ORIGIN_HOST = "mdv.localhost"

logger = logging.getLogger("connector.server")


def browser_session_route_allowed(method: str, path: str) -> bool:
    method = (method or "").upper()
    return any(
        allowed_method == method and pattern.fullmatch(path or "")
        for allowed_method, pattern in BROWSER_SESSION_ALLOWED_ROUTES
    )


def normalize_allowed_origin(value: str) -> str:
    """Validate one configured browser origin and return its canonical form.

    The canonical form (scheme://host[:port], default port omitted) matches what
    browsers send in the Origin header, which CORSMiddleware compares exactly.
    """
    if not isinstance(value, str):
        raise ValueError("invalid_allowed_origin")
    raw = value.strip()
    if not raw or raw in {"*", "null"} or "*" in raw:
        raise ValueError("invalid_allowed_origin")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid_allowed_origin") from exc
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError("invalid_allowed_origin")
    if parsed.username or parsed.password:
        raise ValueError("invalid_allowed_origin")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("invalid_allowed_origin")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise ValueError("invalid_allowed_origin")
    # Plain http is only acceptable for a page served from this machine.
    if scheme == "http" and hostname not in _LOOPBACK_ORIGIN_HOSTS and not (
            hostname == _DESKTOP_ORIGIN_HOST and port in (None, 80)):
        raise ValueError("insecure_allowed_origin")
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 80 if scheme == "http" else 443
    if port is None or port == default_port:
        return f"{scheme}://{host_part}"
    return f"{scheme}://{host_part}:{port}"


def parse_allowed_origins(values: list[str] | str | None) -> list[str]:
    """Parse explicit origin configuration (list or comma-separated string).

    Raises ValueError on any invalid entry rather than silently dropping it.
    """
    if values is None:
        return []
    if isinstance(values, str):
        items = [item for item in values.split(",") if item.strip()]
    else:
        items = list(values)
    normalized: list[str] = []
    for item in items:
        origin = normalize_allowed_origin(item)
        if origin not in normalized:
            normalized.append(origin)
    return normalized


class PairingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pairing_token: str = Field(..., min_length=32, max_length=256)


class DatabaseConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(...)
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=512)
    database: str | None = Field(default=None, min_length=1, max_length=128)


class CompanyTargetRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_id: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(..., min_length=1, max_length=255)
    mode: str = Field(default="COMPANY", min_length=1, max_length=32)
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(..., ge=1, le=65535)
    approval_state: str | None = Field(
        default=None, min_length=1, max_length=32)


class CompanyLoginFields(BaseModel):
    """Per-request MySQL login for a company target.

    The user's own MySQL username/password, supplied in the request body for one
    operation. They are used for that operation's connection only; the connector
    never stores them in the registry, session state, logs, or responses.
    The password is a SecretStr so it cannot leak through model reprs.
    """

    model_config = ConfigDict(extra="forbid")
    username: str = Field(..., min_length=1, max_length=128)
    # Required for password logins and refused for token logins (login_fits).
    password: SecretStr = SecretStr("")

    @field_validator("username")
    @classmethod
    def _username_is_printable(cls, value: str) -> str:
        if not value.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("invalid_username")
        return value

    @field_validator("password")
    @classmethod
    def _password_is_bounded(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if len(secret) > MAX_COMPANY_PASSWORD_LENGTH:
            raise ValueError("invalid_password")
        return value


class CompanyConnectionRequest(CompanyLoginFields):
    target_id: str = Field(..., min_length=1, max_length=128)
    database: str | None = Field(default=None, min_length=1, max_length=128)


class CompanyDiscoveryRequest(CompanyLoginFields):
    pass


class CompanyDiagnosticRequest(CompanyLoginFields):
    """The per-request login and a discovered database. No SQL or query of any kind."""
    database: str = Field(..., min_length=1, max_length=64)


class CompanyExplainRequest(CompanyLoginFields):
    operation: str = Field(..., min_length=1, max_length=32)
    database: str = Field(..., min_length=1, max_length=64)
    table: str = Field(..., min_length=1, max_length=64)


class CompanyValidationRequest(CompanyLoginFields):
    sql: str = Field(..., min_length=1, max_length=MAX_COMPANY_SQL_BYTES)
    database: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("sql")
    @classmethod
    def _sql_within_byte_limit(cls, value: str) -> str:
        # Same contract as the public API (backend.main.MAX_SQL_BYTES): 64 KiB UTF-8.
        if len(value.encode("utf-8")) > MAX_COMPANY_SQL_BYTES:
            raise ValueError("sql_too_large")
        return value


class CompanyConsequenceRequest(CompanyValidationRequest):
    """One statement of a script to map against a discovered database."""
    database: str = Field(..., min_length=1, max_length=64)
    statement: int = Field(default=1, ge=1, le=16)
    include_workload: bool = False


class TargetRequestBody(BaseModel):
    """A target the page asks to add (or, with target_id only, to re-approve).

    Destination metadata and public CA certificates only: unknown fields, and so
    any MySQL login, are rejected.
    """

    model_config = ConfigDict(extra="forbid")
    target_id: str | None = Field(default=None, min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=256)
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    trust: str | None = Field(default=None, max_length=16)
    ca_pem: str | None = Field(default=None, max_length=MAX_CA_BUNDLE_BYTES)


class TargetRequestConfirmBody(BaseModel):
    # The code travels in the body only, never in a URL or a log line.
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(..., min_length=1, max_length=64)
    approval_code: str = Field(..., min_length=1, max_length=16)


D2_EXPLAIN_OPERATIONS = {"EXPLAIN_SELECT", "EXPLAIN_UPDATE", "EXPLAIN_DELETE"}
MAX_EXPLAIN_ROWS = 100
MAX_DISCOVERED_DATABASES = 1000
_MYSQL_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")


PROBE_STAGES = ("dns", "trust", "tcp", "handshake", "tls", "authentication")


class _ProbeConnection(pymysql.connections.Connection):
    """A PyMySQL connection that can sign in and close, and nothing else.

    PyMySQL's connect() follows authentication with SET NAMES (and, when asked, SET
    autocommit, sql_mode or an init command). The first is skipped here, the others are
    never asked for, and every command is refused, so a change in the driver fails
    closed instead of sending SQL. close() still sends COM_QUIT, which is not a command
    through this method.
    """

    greeted = False
    tls_version: str | None = None

    def set_character_set(self, charset, collation=None):
        return None

    def _execute_command(self, command, sql):
        raise RuntimeError("the connection test sends no command")

    def _get_server_information(self):
        super()._get_server_information()
        self.greeted = True

    def _request_authentication(self):
        try:
            super()._request_authentication()
        finally:
            sock = self._sock
            if isinstance(sock, ssl.SSLSocket):
                self.tls_version = sock.version()

    def _force_close(self):
        sock = getattr(self, "_sock", None)
        if isinstance(sock, ssl.SSLSocket):
            self.tls_version = sock.version() or self.tls_version
        super()._force_close()


@dataclass
class PairingRecord:
    token: str
    expires_at: float
    used: bool = False
    scope: str = SESSION_SCOPE_OPERATOR


@dataclass
class SessionRecord:
    token: str
    expires_at: float
    origin: str
    created_at: float
    scope: str = SESSION_SCOPE_OPERATOR


@dataclass(frozen=True)
class CompanyTargetDestination:
    hostname: str
    validated_ip: str
    address_family: int
    port: int
    # Set by destination validation; the connection takes the target's TLS trust
    # policy from the registry through it, never from the caller.
    target_id: str | None = None


@dataclass
class PendingTargetRequest:
    """A target request awaiting the console approval code. Memory only."""

    request_id: str
    session_token: str = field(repr=False)
    code: str = field(repr=False)
    target_id: str
    display_name: str
    host: str
    port: int
    tls_policy: str
    addresses: list[str]
    expires_at: float
    reapproval: bool = False
    bundle: bytes | None = field(default=None, repr=False)
    failed_codes: int = 0
    # (target_id, host, port, tls_policy) of the target this one replaces.
    replaces: tuple[str, str, int, str] | None = None


@dataclass
class ConnectorRuntime:
    bind_host: str = DEFAULT_BIND_HOST
    port: int = DEFAULT_PORT
    max_payload_bytes: int = MAX_PAYLOAD_BYTES
    allows_database: bool = False
    database_capabilities: list[str] = field(default_factory=list)
    allowed_origins: list[str] = field(
        default_factory=lambda: list(DEFAULT_ALLOWED_ORIGINS)
    )
    session_ttl_seconds: int = 3600
    pairing_ttl_seconds: int = 300
    max_failed_pairing_attempts: int = PAIRING_RATE_LIMIT_MAX_FAILURES
    pairing_fail_window_seconds: float = PAIRING_RATE_LIMIT_WINDOW_SECONDS
    company_tls_ca_path: str | None = None
    pairing_tokens: dict[str, PairingRecord] = field(default_factory=dict)
    sessions: dict[str, SessionRecord] = field(default_factory=dict)
    company_targets: CompanyTargetRegistry = field(
        default_factory=CompanyTargetRegistry)
    # Discovery state keyed by (target_id, session_token): sessions never share or
    # overwrite each other's discovered database lists.
    company_database_scopes: dict[tuple[str, str | None], dict[str, Any]] = field(
        default_factory=dict)
    company_scope_versions: dict[str, int] = field(default_factory=dict)
    # Per-process key for binding discovery state to the MySQL login that produced
    # it. Never persisted; a restart invalidates every discovery result anyway.
    login_binding_key: bytes = field(
        default_factory=lambda: secrets.token_bytes(32), repr=False)
    failed_pairing_attempts: list[float] = field(default_factory=list)
    deleted_target_ids: set[str] = field(default_factory=set)
    company_tls_required: bool = True
    company_tls_client_cert_path: str | None = None
    company_tls_client_key_path: str | None = None
    # None keeps the registry in memory (tests, library use). The launcher always
    # provides a store so approved targets survive restarts.
    registry_store: TargetRegistryStore | None = None
    # Connection profiles by target id (connector/access.py). Loaded with the registry.
    access: dict[str, TargetAccess] = field(default_factory=dict)
    access_store: AccessStore | None = None
    access_unavailable: bool = False
    # SSH passwords and key passphrases typed by the user. Memory only, keyed by the
    # exact destination and settings they were typed for.
    access_secrets: dict[str, dict[str, str]] = field(default_factory=dict, repr=False)
    target_requests: dict[str, PendingTargetRequest] = field(default_factory=dict)
    failed_approval_attempts: list[float] = field(default_factory=list)
    # Seconds per target, set by the desktop application. It bounds the TCP connect and
    # each read and write; other targets keep the caller's default.
    connect_timeouts: dict[str, int] = field(default_factory=dict)
    # Writes a block of text to the operator's console. Only the launcher sets it,
    # and only with an interactive terminal; without it, page requests are refused.
    approval_notifier: Callable[[str], None] | None = field(default=None, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def _now(self) -> float:
        return time.time()

    def _random_token(self, length: int) -> str:
        return secrets.token_urlsafe(length)

    def issue_pairing_token(
        self,
        expires_in_seconds: int | None = None,
        *,
        scope: str = SESSION_SCOPE_OPERATOR,
    ) -> str:
        # Pairing tokens are only issued in-process (launcher or tests); there is
        # deliberately no HTTP route that issues one.
        if scope not in SESSION_SCOPES:
            raise ValueError("invalid_session_scope")
        ttl = expires_in_seconds if expires_in_seconds is not None else self.pairing_ttl_seconds
        token = self._random_token(PAIRING_TOKEN_BYTES)
        now = self._now()
        with self.lock:
            self.pairing_tokens[token] = PairingRecord(
                token=token,
                expires_at=now + max(ttl, 0),
                used=False,
                scope=scope,
            )
        return token

    def issue_browser_pairing_token(self, expires_in_seconds: int | None = None) -> str:
        """Issue a single-use pairing code for the served validator page."""
        return self.issue_pairing_token(expires_in_seconds, scope=SESSION_SCOPE_BROWSER)

    def session_scope(self, session_token: str | None) -> str | None:
        """Return the scope of a known session, or None if the token is unknown."""
        if not session_token:
            return None
        with self.lock:
            record = self.sessions.get(session_token)
            return record.scope if record is not None else None

    def _consume_pairing_token(self, token: str) -> bool:
        with self.lock:
            record = self.pairing_tokens.get(token)
            if record is None:
                return False
            if record.expires_at <= self._now():
                del self.pairing_tokens[token]
                return False
            if record.used:
                return False
            record.used = True
            return True

    def create_session_for_pairing_token(self, token: str, origin: str = "unknown") -> str | None:
        with self.lock:
            record = self.pairing_tokens.get(token)
            if record is None:
                return None
            if record.expires_at <= self._now():
                del self.pairing_tokens[token]
                return None
            if record.used:
                return None
            record.used = True
            scope = record.scope

        session_token = self._random_token(SESSION_TOKEN_BYTES)
        now = self._now()
        with self.lock:
            self.sessions[session_token] = SessionRecord(
                token=session_token,
                expires_at=now + self.session_ttl_seconds,
                origin=origin,
                created_at=now,
                scope=scope,
            )
        return session_token

    def validate_origin(self, origin: str | None) -> bool:
        if not origin:
            return False
        if origin == "*":
            return False
        raw = origin.strip()
        if not raw:
            return False
        try:
            parsed = urlsplit(raw)
        except ValueError:
            return False
        if parsed.scheme not in {"http", "https"}:
            return False
        hostname = parsed.hostname.lower() if parsed.hostname else None
        if not hostname:
            return False
        port = parsed.port or (80 if parsed.scheme.lower() == "http" else 443)
        normalized = (parsed.scheme.lower(), hostname, port)
        allowed = []
        for candidate in self.allowed_origins:
            if not candidate:
                continue
            try:
                parsed_candidate = urlsplit(candidate.strip())
            except ValueError:
                continue
            candidate_host = parsed_candidate.hostname.lower(
            ) if parsed_candidate.hostname else None
            if not candidate_host or parsed_candidate.scheme.lower() not in {"http", "https"}:
                continue
            candidate_port = parsed_candidate.port or (
                80 if parsed_candidate.scheme.lower() == "http" else 443)
            allowed.append((parsed_candidate.scheme.lower(),
                           candidate_host, candidate_port))
        return normalized in allowed

    def validate_session(self, session_token: str | None, origin: str | None) -> tuple[bool, str | None]:
        if not session_token:
            return False, "invalid_session"
        with self.lock:
            record = self.sessions.get(session_token)
            if record is None:
                return False, "invalid_session"
            if record.expires_at <= self._now():
                del self.sessions[session_token]
                self._drop_session_scopes_locked(session_token)
                return False, "session_expired"
            if origin and record.origin.lower() != origin.lower():
                return False, "invalid_session"
            return True, None

    def _validate_mysql_identifier(self, value: str | None, *, field_name: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"invalid_{field_name}")
        cleaned = value.strip()
        if not cleaned or re.fullmatch(r"[A-Za-z0-9_]+", cleaned) is None:
            raise ValueError(f"invalid_{field_name}")
        return cleaned

    def build_bounded_explain_sql(
        self,
        *,
        target_id: str,
        operation: str,
        scope: dict[str, Any],
    ) -> str:
        if operation not in D2_EXPLAIN_OPERATIONS:
            raise ValueError("unsupported_evidence_operation")
        if not isinstance(scope, dict):
            raise ValueError("invalid_explain_statement")

        table = scope.get("table")
        normalized_table = self._validate_mysql_identifier(
            table, field_name="table")
        if normalized_table is None:
            raise ValueError("invalid_explain_statement")

        database = scope.get("database")
        normalized_database = self._validate_mysql_identifier(
            database, field_name="database")

        qualified_table = f"`{normalized_table}`"
        if normalized_database is not None:
            qualified_table = f"`{normalized_database}`.`{normalized_table}`"

        if operation == "EXPLAIN_SELECT":
            statement = f"SELECT * FROM {qualified_table} WHERE 1 = 0"
        elif operation == "EXPLAIN_UPDATE":
            column = "id"
            if isinstance(scope.get("columns"), list) and scope["columns"]:
                first_column = scope["columns"][0]
                normalized_column = self._validate_mysql_identifier(
                    first_column, field_name="column")
                if normalized_column is not None:
                    column = normalized_column
            statement = f"UPDATE {qualified_table} SET `{column}` = `{column}` WHERE 1 = 0"
        elif operation == "EXPLAIN_DELETE":
            statement = f"DELETE FROM {qualified_table} WHERE 1 = 0"
        else:
            raise ValueError("unsupported_evidence_operation")

        return f"EXPLAIN {statement};"

    @staticmethod
    def require_read_only_session(connection: Any):
        """Return the connection as a confirmed read-only session, or close it and fail.

        Every company evidence connection goes through this: MySQL must report
        @@SESSION.transaction_read_only = 1 after SET SESSION TRANSACTION READ ONLY.
        The validator never needs, and never relies on, write privileges.
        """
        try:
            read_only = enforce_read_only_session(connection)
        except Exception:
            read_only = None
        if read_only is None:
            try:
                connection.close()
            except Exception:
                pass
            raise ValueError("database_connection_failed")
        return read_only

    def execute_bounded_explain_statement(
        self,
        *,
        target_id: str,
        operation: str,
        scope: dict[str, Any],
        sql_digest: str,
        username: str,
        password: str,
        database: str | None = None,
        connect_timeout: int = 3,
    ) -> dict[str, Any]:
        if operation not in D2_EXPLAIN_OPERATIONS:
            raise ValueError("unsupported_evidence_operation")
        if operation != "EXPLAIN_SELECT":
            # EXPLAIN UPDATE/DELETE needs a writable session and write privileges; the
            # company connection is read-only, so a write plan is never requested.
            raise ValueError("plan_not_collected_read_only")
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError("invalid_explain_statement")

        target = self.company_targets.get(target_id)
        if target is None or not self.company_targets.is_approved(target_id):
            raise ValueError("company_target_not_approved")

        try:
            explains_sql = self.build_bounded_explain_sql(
                target_id=target_id,
                operation=operation,
                scope=scope,
            )
        except ValueError:
            raise

        actual_digest = hashlib.sha256(
            explains_sql.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(actual_digest, sql_digest):
            raise ValueError("invalid_evidence_authorization")

        try:
            destination = self.resolve_and_validate_approved_company_target(
                target_id)
            connection = self.connect_company_target_mysql(
                destination,
                username=username,
                password=password,
                database=database or scope.get("database"),
                connect_timeout=connect_timeout,
                tls_hostname=target.tls_hostname or target.host,
                tls_ca_path=self.company_tls_ca_path,
            )
            connection = self.require_read_only_session(connection)
            cursor = None
            try:
                cursor = connection.cursor()
                cursor.execute(explains_sql)
                raw_rows = cursor.fetchmany(MAX_EXPLAIN_ROWS + 1)
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                if connection is not None:
                    try:
                        connection.close()
                    except Exception:
                        pass
        except Exception as exc:  # pragma: no cover - defensive guard
            raise ValueError("explain_execution_failed") from exc

        sanitized_rows = []
        for row in raw_rows[:MAX_EXPLAIN_ROWS]:
            if isinstance(row, Mapping):
                row_values = row
            elif isinstance(row, (tuple, list)):
                row_values = dict(zip(
                    ("id", "select_type", "table", "partitions", "type",
                     "possible_keys", "key", "key_len", "ref", "rows",
                     "filtered", "Extra"), row))
            else:
                continue
            sanitized = {
                "id": row_values.get("id"),
                "select_type": row_values.get("select_type"),
                "table": row_values.get("table"),
                "partitions": row_values.get("partitions"),
                "type": row_values.get("type"),
                "possible_keys": row_values.get("possible_keys"),
                "key": row_values.get("key"),
                "key_len": row_values.get("key_len"),
                "ref": row_values.get("ref"),
                "rows": row_values.get("rows"),
                "filtered": row_values.get("filtered"),
                "Extra": row_values.get("Extra"),
            }
            sanitized_rows.append(sanitized)

        return {
            "status": "authorized",
            "target_id": target_id,
            "operation": operation,
            "database": scope.get("database"),
            "rows": sanitized_rows,
            "truncated": len(raw_rows) > MAX_EXPLAIN_ROWS,
            "complete": len(raw_rows) <= MAX_EXPLAIN_ROWS,
            "warnings": [],
            "explain_sql": explains_sql,
        }

    def unpair_session(self, session_token: str | None) -> bool:
        if not session_token:
            return False
        with self.lock:
            if session_token in self.sessions:
                del self.sessions[session_token]
                # Only this session's discovery state goes; other sessions keep theirs.
                # An in-flight discovery for this session cannot commit afterwards
                # because discover_company_databases re-checks the session.
                self._drop_session_scopes_locked(session_token)
                return True
        return False

    def _drop_session_scopes_locked(self, session_token: str) -> None:
        for key in [key for key in self.company_database_scopes if key[1] == session_token]:
            del self.company_database_scopes[key]
        # A session's pending target request ends with the session (unpair or expiry).
        for request_id in [rid for rid, item in self.target_requests.items()
                           if item.session_token == session_token]:
            del self.target_requests[request_id]

    def trim_failed_pairing_attempts_locked(self) -> None:
        now = self._now()
        cutoff = now - self.pairing_fail_window_seconds
        self.failed_pairing_attempts = [
            ts for ts in self.failed_pairing_attempts if ts > cutoff
        ]
        if len(self.failed_pairing_attempts) > self.max_failed_pairing_attempts:
            self.failed_pairing_attempts = self.failed_pairing_attempts[-self.max_failed_pairing_attempts:]

    def prune_failed_pairing_attempts(self) -> list[float]:
        with self.lock:
            self.trim_failed_pairing_attempts_locked()
            return list(self.failed_pairing_attempts)

    def is_pairing_rate_limited(self) -> bool:
        with self.lock:
            self.trim_failed_pairing_attempts_locked()
            return len(self.failed_pairing_attempts) >= self.max_failed_pairing_attempts

    def record_failed_pairing_attempt(self) -> None:
        with self.lock:
            self.trim_failed_pairing_attempts_locked()
            self.failed_pairing_attempts.append(self._now())
            if len(self.failed_pairing_attempts) > self.max_failed_pairing_attempts:
                self.failed_pairing_attempts = self.failed_pairing_attempts[-self.max_failed_pairing_attempts:]

    # ------------------------------------------------------------------
    # Target registry operations (operator only).
    #
    # Every mutation of the registry goes through these methods so that the
    # operator HTTP routes and the launcher's operator console share one
    # implementation. With a registry_store configured, each mutation is
    # persisted atomically before it is considered done; if the write fails the
    # in-memory registry is rolled back and the operation fails.
    # ------------------------------------------------------------------

    def load_registry(self) -> None:
        """Replace the in-memory registry with the persisted one (raises on corruption)."""
        if self.registry_store is None:
            return
        targets, retired = self.registry_store.load()
        with self.lock:
            self.company_targets.targets = targets
            self.deleted_target_ids = set(retired)
            self.company_database_scopes.clear()
            self._load_access_locked()

    # ------------------------------------------------------------------
    # Connection profiles. See connector/access.py.
    # ------------------------------------------------------------------

    def _load_access_locked(self) -> None:
        self.access_store = AccessStore(access_path(self.registry_store.path))
        self.access_secrets.clear()
        try:
            loaded = self.access_store.load()
        except AccessError:
            logger.error("connection profiles unreadable: company connections are refused")
            self.access, self.access_unavailable = {}, True
            return
        self.access_unavailable = False
        self.access = {key: value for key, value in loaded.items() if key in self.company_targets.targets}
        if len(self.access) != len(loaded):
            try:
                self.access_store.save(self.access)
            except AccessError:
                logger.warning("unused connection profiles not removed")

    def save_access(self, target_id: str, entry: TargetAccess | None) -> None:
        """Replace one target's profiles (None removes them). Written before it is used."""
        with self.lock:
            if self.access_unavailable:
                raise AccessError("connection_profiles_unavailable")
            if entry is None and target_id not in self.access:
                return
            updated = dict(self.access)
            if entry is None:
                del updated[target_id]
            else:
                updated[target_id] = entry
            if self.access_store is not None:
                self.access_store.save(updated)
            self.access = updated
            self._invalidate_target_scopes_locked(target_id)
            current = {secret_binding(key, value.host, value.port, profile)
                       for key, value in updated.items() for profile in value.profiles.values()}
            for binding in [b for b in self.access_secrets if b not in current]:
                del self.access_secrets[binding]

    def active_profile(self, target_id: str) -> Profile | None:
        """None means the built-in method: direct, with a MySQL password."""
        with self.lock:
            if self.access_unavailable:
                raise AccessError("connection_profiles_unavailable")
            entry = self.access.get(target_id)
            if entry is None:
                return None
            target = self.company_targets.get(target_id)
            if target is None or (entry.host.lower(), entry.port) != (target.host.lower(), target.port):
                raise AccessError("profile_destination_mismatch")
            return entry.profiles[entry.active] if entry.active else None

    def set_profile_secrets(self, target_id: str, profile: Profile, **secrets_typed: str) -> None:
        with self.lock:
            entry = self.access[target_id]
            kept = self.access_secrets.setdefault(
                secret_binding(target_id, entry.host, entry.port, profile), {})
            kept.update({key: value for key, value in secrets_typed.items() if value})

    def profile_secrets(self, target_id: str, profile: Profile | None) -> dict[str, str]:
        with self.lock:
            entry = self.access.get(target_id)
            if entry is None or profile is None:
                return {}
            return dict(self.access_secrets.get(
                secret_binding(target_id, entry.host, entry.port, profile), {}))

    def login_fits(self, target_id: str, password: str) -> bool:
        """A password for a password login, and none for a token login."""
        try:
            profile = self.active_profile(target_id)
        except AccessError:
            return True  # the connection itself refuses, with the reason
        return bool(password) == (profile is None or profile.auth == AUTH_PASSWORD)

    def _login_password(self, profile: Profile | None, target: CompanyTarget,
                        username: str, password: str) -> str:
        """What is sent to MySQL: the typed password, or a token made now. Never one
        in place of the other."""
        if profile is not None and profile.username and username != profile.username:
            raise AccessError("profile_username_mismatch")
        if profile is None or profile.auth == AUTH_PASSWORD:
            if not password:
                raise AccessError("password_required")
            return password
        if password:
            raise AccessError("password_not_used")
        validate_profile(profile)
        try:
            return cloud_tokens.fetch_token(profile, target.host, target.port)
        except cloud_tokens.TokenError as exc:
            raise AccessError(str(exc)) from None

    def _open_transport(self, destination: CompanyTargetDestination, profile: Profile | None,
                        timeout: int, on_host_verified=None):
        """A connected socket to the approved database address: direct, or through the
        profile's SSH bastion."""
        direct = profile is None or profile.transport == "direct"
        if not direct and (profile.transport != "ssh" or profile.ssh is None):
            raise AccessError("connection_profiles_unavailable")  # never fall back to direct
        if direct:
            sock = socket.socket(destination.address_family, socket.SOCK_STREAM)
            try:
                sock.settimeout(timeout)
                sock.connect((destination.validated_ip, destination.port))
            except BaseException:
                sock.close()
                raise
            return sock
        ssh = profile.ssh
        secret = self.profile_secrets(destination.target_id, profile).get("ssh")
        # The bastion gets the database's DNS rules: the approved addresses and no others.
        try:
            addresses = build_company_dns_identity_snapshot(ssh.host)["addresses"]
        except ValueError:
            raise AccessError("ssh_dns_failed") from None
        if addresses != sorted(set(ssh.addresses)):
            raise AccessError("ssh_dns_identity_mismatch")
        try:
            tunnel = ssh_tunnel.open_tunnel(
                ssh, address=addresses[0],
                family=socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET,
                destination=(destination.validated_ip, destination.port),
                secret=secret, on_host_verified=on_host_verified)
        except ssh_tunnel.TunnelError as exc:
            raise AccessError(str(exc)) from None
        tunnel.client.settimeout(timeout)
        return tunnel.client

    def _load_client_certificate(self, context: ssl.SSLContext, target_id: str | None,
                                 profile: Profile | None) -> None:
        """The profile's client certificate, else the one configured for the connector."""
        if profile is None or profile.client_cert_path is None:
            cert, key = self.company_tls_client_cert_path, self.company_tls_client_key_path
            if not cert:
                return
            passphrase = ""
        else:
            cert, key = profile.client_cert_path, profile.client_key_path
            passphrase = self.profile_secrets(target_id, profile).get("client_key", "")
            try:
                for path in (cert, key):
                    check_local_path(path)
                check_certificate_dates(cert)
            except AccessError:
                raise
            except (OSError, ValueError):
                raise AccessError("client_certificate_unusable") from None
        try:
            # A callable, so that OpenSSL never asks for a passphrase on a terminal.
            context.load_cert_chain(cert, key, password=lambda: passphrase.encode("utf-8"))
        except (ValueError, OSError):
            raise AccessError("client_certificate_unusable") from None

    def _registry_state_locked(self) -> tuple[dict[str, CompanyTarget], set[str]]:
        return copy.deepcopy(self.company_targets.targets), set(self.deleted_target_ids)

    def _persist_registry_locked(self, previous: tuple[dict[str, CompanyTarget], set[str]]) -> None:
        if self.registry_store is None:
            return
        try:
            self.registry_store.save(
                self.company_targets.targets, self.deleted_target_ids, now=self._now())
        except RegistryError:
            self.company_targets.targets, self.deleted_target_ids = previous
            self.company_database_scopes.clear()
            logger.warning("target registry write failed; change rolled back")
            raise

    def _invalidate_target_scopes_locked(self, target_id: str) -> None:
        self.company_scope_versions[target_id] = self.company_scope_versions.get(
            target_id, 0) + 1
        for key in [key for key in self.company_database_scopes if key[0] == target_id]:
            del self.company_database_scopes[key]

    def register_company_target(self, target: CompanyTarget) -> CompanyTarget:
        with self.lock:
            if target.target_id in self.deleted_target_ids:
                raise ValueError("deleted_company_target_id_reserved")
            previous = self._registry_state_locked()
            now = self._now()
            target.created_at = now
            target.updated_at = now
            registered = self.company_targets.register(target)
            self._persist_registry_locked(previous)
            return self.company_targets.get(registered.target_id) or registered

    def approve_company_target(self, target_id: str, *, allow_reapproval: bool = False) -> CompanyTarget:
        """Snapshot the host's DNS identity and mark the target approved.

        A target in ``needs_reapproval`` is only re-approved when the operator asks
        for it explicitly (``allow_reapproval``), after re-checking the host.
        """
        with self.lock:
            target = self.company_targets.get(target_id)
            if target is None:
                raise CompanyTargetOperationError("unknown_company_target", 404)
            if target.approval_state == "approved" and target.dns_identity_snapshot is None:
                previous = self._registry_state_locked()
                target.approval_state = "needs_reapproval"
                self._persist_registry_locked(previous)
            if target.approval_state == "needs_reapproval" and not allow_reapproval:
                raise CompanyTargetOperationError("company_target_needs_reapproval", 409)
            host = target.host

        # DNS resolution happens outside the lock so it cannot stall other requests.
        try:
            snapshot = build_company_dns_identity_snapshot(host)
        except ValueError as exc:
            with self.lock:
                current = self.company_targets.get(target_id)
                if current is not None and current.host == host:
                    previous = self._registry_state_locked()
                    current.approval_state = "needs_reapproval"
                    current.updated_at = self._now()
                    self._invalidate_target_scopes_locked(target_id)
                    self._persist_registry_locked(previous)
            raise CompanyTargetOperationError(str(exc), 400) from exc

        with self.lock:
            current = self.company_targets.get(target_id)
            if current is None or current.host != host:
                raise CompanyTargetOperationError("company_target_changed", 409)
            previous = self._registry_state_locked()
            now = self._now()
            current.dns_identity_snapshot = snapshot
            current.dns_snapshot_created_at = now
            current.tls_hostname = current.host
            current.approval_state = "approved"
            if current.approved_at is None:
                current.approved_at = now
            current.updated_at = now
            self._invalidate_target_scopes_locked(target_id)
            self._persist_registry_locked(previous)
            return current

    def revoke_company_target(self, target_id: str) -> CompanyTarget:
        """Deactivate a target: no further use until an operator approves it again."""
        with self.lock:
            target = self.company_targets.get(target_id)
            if target is None:
                raise CompanyTargetOperationError("unknown_company_target", 404)
            previous = self._registry_state_locked()
            target.approval_state = "revoked"
            target.dns_identity_snapshot = None
            target.dns_snapshot_created_at = None
            target.tls_hostname = None
            target.updated_at = self._now()
            self._invalidate_target_scopes_locked(target_id)
            self._persist_registry_locked(previous)
        return target

    def rename_company_target(self, target_id: str, display_name: str) -> None:
        """Change the label only. The destination and its approval are untouched."""
        name = validate_display_name(display_name)
        with self.lock:
            target = self.company_targets.get(target_id)
            if target is None:
                raise CompanyTargetOperationError("unknown_company_target", 404)
            previous = self._registry_state_locked()
            # A copy replaces the object, so that a failed save rolls the name back.
            self.company_targets.targets[target_id] = replace(target, display_name=name, updated_at=self._now())
            self._persist_registry_locked(previous)

    def delete_company_target(self, target_id: str) -> None:
        """Remove a target permanently; its identifier can never be reused."""
        with self.lock:
            if target_id not in self.company_targets.targets:
                raise CompanyTargetOperationError("unknown_company_target", 404)
            previous = self._registry_state_locked()
            self.deleted_target_ids.add(target_id)
            del self.company_targets.targets[target_id]
            self._invalidate_target_scopes_locked(target_id)
            self._persist_registry_locked(previous)
            # Only now: had this gone first and the save failed, the target that remains
            # would have lost its method and connected directly.
            self._drop_access_quietly(target_id)

    def _drop_access_quietly(self, target_id: str) -> None:
        try:
            self.save_access(target_id, None)
        except AccessError as error:
            logger.warning("connection profiles not removed (%s)", error)

    # ------------------------------------------------------------------
    # Target requests from the page. A browser session may only *ask* for a
    # target. Approval needs the one-time code that is shown only in the
    # connector console, next to the exact host, port, resolved addresses and
    # TLS trust that will be approved. A request never opens a connection.
    # ------------------------------------------------------------------

    def _trust_dir(self) -> Path | None:
        if self.registry_store is None:
            return None
        return self.registry_store.path.parent / "trust"

    def _prune_target_requests_locked(self) -> None:
        now = self._now()
        for request_id in [
            rid for rid, item in self.target_requests.items()
            if item.expires_at <= now
            or self.sessions.get(item.session_token) is None
            or self.sessions[item.session_token].expires_at <= now
        ]:
            del self.target_requests[request_id]

    def is_approval_rate_limited(self) -> bool:
        with self.lock:
            cutoff = self._now() - APPROVAL_RATE_LIMIT_WINDOW_SECONDS
            self.failed_approval_attempts = [
                ts for ts in self.failed_approval_attempts if ts > cutoff][-APPROVAL_RATE_LIMIT_MAX_FAILURES:]
            return len(self.failed_approval_attempts) >= APPROVAL_RATE_LIMIT_MAX_FAILURES

    def _requested_trust(self, trust: str | None, ca_pem: str | None) -> tuple[str, bytes | None]:
        """The explicit trust choice of a new request: (tls_policy, bundle bytes)."""
        if trust in {TLS_POLICY_CONFIGURED, TLS_POLICY_SYSTEM} and ca_pem is not None:
            raise CompanyTargetOperationError("invalid_target_request", 400)
        if trust == TLS_POLICY_CONFIGURED:
            if not self.company_tls_ca_path:
                raise CompanyTargetOperationError("tls_ca_not_configured", 409)
            return TLS_POLICY_CONFIGURED, None
        if trust == TLS_POLICY_SYSTEM:
            try:
                _system_trust_context()
            except ValueError as exc:
                raise CompanyTargetOperationError(str(exc), 409) from exc
            return TLS_POLICY_SYSTEM, None
        if trust == "bundle":
            if self._trust_dir() is None:
                raise CompanyTargetOperationError("trust_storage_unavailable", 409)
            try:
                data = validate_ca_bundle(ca_pem)
            except ValueError as exc:
                raise CompanyTargetOperationError(str(exc), 400) from exc
            return "bundle:" + hashlib.sha256(data).hexdigest(), data
        raise CompanyTargetOperationError("invalid_trust_policy", 400)

    def _trust_description(self, tls_policy: str, bundle: bytes) -> str:
        kind, digest = parse_tls_policy(tls_policy)
        if kind == TLS_POLICY_CONFIGURED:
            return "connector CA bundle " + console_text(self.company_tls_ca_path or "")
        if kind == TLS_POLICY_SYSTEM:
            return "Windows certificate store"
        count, subjects = _ca_subjects(bundle)
        lines = ["uploaded CA bundle, SHA-256 %s, %d CA certificate(s)" % (digest, count)]
        lines += ["               " + console_text(subject) for subject in subjects]
        if count > len(subjects):
            lines.append("               (and %d more)" % (count - len(subjects)))
        return "\n".join(lines)

    @staticmethod
    def _destination(target: CompanyTarget) -> tuple[str, str, int, str]:
        return (target.target_id, target.host.lower(), target.port, target.tls_policy or TLS_POLICY_CONFIGURED)

    def create_target_request(self, session_token: str, body: TargetRequestBody,
                              *, replaces: str | None = None) -> PendingTargetRequest:
        """``replaces`` (desktop application only, never part of a request body) names a
        saved target that this new one takes the place of once it is confirmed."""
        if self.approval_notifier is None:
            raise CompanyTargetOperationError("approval_console_unavailable", 409)
        previous_addresses = None
        bundle = None
        replaced = None
        if replaces is not None:
            with self.lock:
                old = self.company_targets.get(replaces)
                if old is None or body.target_id is not None:
                    raise CompanyTargetOperationError("unknown_company_target", 404)
                replaced = self._destination(old)
        if body.target_id is not None:
            # Re-approval of an existing target: nothing about it can be changed here.
            if any(value is not None for value in (body.display_name, body.host, body.port, body.trust, body.ca_pem)):
                raise CompanyTargetOperationError("invalid_target_request", 400)
            with self.lock:
                existing = self.company_targets.get(body.target_id)
                if existing is None:
                    raise CompanyTargetOperationError("unknown_company_target", 404)
                if existing.approval_state not in {"approved", "needs_reapproval"}:
                    raise CompanyTargetOperationError("company_target_not_reapprovable", 409)
                target_id, display_name, host, port = (
                    existing.target_id, existing.display_name, existing.host, existing.port)
                tls_policy = existing.tls_policy or TLS_POLICY_CONFIGURED
                snapshot = existing.dns_identity_snapshot or {}
                previous_addresses = list(snapshot.get("addresses") or [])
            try:
                kind, digest = parse_tls_policy(tls_policy)
                bundle = self._load_trust_bundle(digest) if kind == "bundle" else None
            except ValueError as exc:
                raise CompanyTargetOperationError("trust_policy_unavailable", 409) from exc
        else:
            try:
                display_name = validate_display_name(body.display_name)
                host = (body.host or "").strip().lower()
                port = body.port
                validate_company_target(CompanyTarget(
                    target_id="request", display_name=display_name, host=host,
                    port=port if port is not None else 0, approval_state="pending"))
            except ValueError as exc:
                raise CompanyTargetOperationError(str(exc), 400) from exc
            tls_policy, bundle = self._requested_trust(body.trust, body.ca_pem)
            target_id = None
            with self.lock:
                if any(t.host.lower() == host and t.port == port and t.target_id != replaces
                       for t in self.company_targets.targets.values()):
                    raise CompanyTargetOperationError("company_target_exists", 409)
            if replaced is not None and replaced[1:] == (host, port, tls_policy):
                raise CompanyTargetOperationError("company_target_unchanged", 409)

        # DNS only: no connection to the target is made for a request.
        try:
            snapshot = build_company_dns_identity_snapshot(host)
        except ValueError as exc:
            raise CompanyTargetOperationError(str(exc), 400) from exc
        code = "".join(secrets.choice(APPROVAL_CODE_ALPHABET) for _ in range(APPROVAL_CODE_LENGTH))

        with self.lock:
            self._prune_target_requests_locked()
            # One open request per session: a new one replaces the previous one.
            for request_id in [rid for rid, item in self.target_requests.items()
                               if item.session_token == session_token]:
                del self.target_requests[request_id]
            if len(self.target_requests) >= MAX_PENDING_TARGET_REQUESTS:
                raise CompanyTargetOperationError("target_request_limit_reached", 429)
            if target_id is None:
                taken = set(self.company_targets.targets) | self.deleted_target_ids | {
                    item.target_id for item in self.target_requests.values()}
                target_id = "ui-" + secrets.token_hex(4)
                while target_id in taken:
                    target_id = "ui-" + secrets.token_hex(4)
            request = PendingTargetRequest(
                request_id=secrets.token_urlsafe(16), session_token=session_token, code=code,
                target_id=target_id, display_name=display_name, host=host, port=port,
                tls_policy=tls_policy, addresses=list(snapshot["addresses"]),
                expires_at=self._now() + TARGET_REQUEST_TTL_SECONDS,
                reapproval=previous_addresses is not None, bundle=bundle, replaces=replaced)
            self.target_requests[request.request_id] = request

        try:
            self.approval_notifier(format_target_request_block(
                request, trust=self._trust_description(tls_policy, bundle),
                previous_addresses=previous_addresses))
        except Exception as exc:
            with self.lock:
                self.target_requests.pop(request.request_id, None)
            raise CompanyTargetOperationError("approval_console_unavailable", 409) from exc
        return request

    def confirm_target_request(self, session_token: str, request_id: str, approval_code: str) -> CompanyTarget:
        if self.is_approval_rate_limited():
            raise CompanyTargetOperationError("approval_rate_limited", 429)
        supplied = _normalize_approval_code(approval_code)
        with self.lock:
            self._prune_target_requests_locked()
            request = self.target_requests.get(request_id)
            if request is None or not hmac.compare_digest(
                    request.session_token.encode("utf-8"), session_token.encode("utf-8")):
                self.failed_approval_attempts.append(self._now())
                raise CompanyTargetOperationError("target_request_not_found", 404)
            if not hmac.compare_digest(request.code.encode("utf-8"), supplied.encode("utf-8")):
                self.failed_approval_attempts.append(self._now())
                request.failed_codes += 1
                if request.failed_codes >= MAX_FAILED_CODES_PER_TARGET_REQUEST:
                    del self.target_requests[request_id]
                    raise CompanyTargetOperationError("target_request_cancelled", 403)
                raise CompanyTargetOperationError("approval_code_invalid", 403)
            # Single use: consumed before anything else, so a replay finds nothing.
            del self.target_requests[request_id]

        # The addresses approved are exactly the ones the console showed.
        try:
            snapshot = build_company_dns_identity_snapshot(request.host)
        except ValueError as exc:
            raise CompanyTargetOperationError(str(exc), 400) from exc
        if snapshot["addresses"] != request.addresses:
            raise CompanyTargetOperationError("dns_changed_since_request", 409)
        kind, digest = parse_tls_policy(request.tls_policy)
        if kind == "bundle":
            # Trust material is written (and re-read) before the registry refers to it.
            try:
                self._store_trust_bundle(request.bundle, digest)
                self._load_trust_bundle(digest)
            except (OSError, ValueError) as exc:
                raise CompanyTargetOperationError("trust_bundle_unavailable", 500) from exc

        with self.lock:
            now = self._now()
            previous = self._registry_state_locked()
            if request.reapproval:
                current = self.company_targets.get(request.target_id)
                if (current is None or current.host != request.host or current.port != request.port
                        or (current.tls_policy or TLS_POLICY_CONFIGURED) != request.tls_policy
                        or current.approval_state not in {"approved", "needs_reapproval"}):
                    raise CompanyTargetOperationError("company_target_changed", 409)
            else:
                old_id = None
                if request.replaces is not None:
                    old = self.company_targets.get(request.replaces[0])
                    if old is None or self._destination(old) != request.replaces:
                        raise CompanyTargetOperationError("company_target_changed", 409)
                    old_id = old.target_id
                if (request.target_id in self.company_targets.targets
                        or request.target_id in self.deleted_target_ids
                        or any(t.host.lower() == request.host and t.port == request.port and t.target_id != old_id
                               for t in self.company_targets.targets.values())):
                    raise CompanyTargetOperationError("company_target_exists", 409)
                if old_id is not None:
                    if self.access_unavailable:
                        raise CompanyTargetOperationError("connection_profiles_unavailable", 409)
                    entry = self.access.get(old_id)
                    if entry is not None:
                        try:
                            self.save_access(request.target_id,
                                             replace(entry, host=request.host, port=request.port))
                        except AccessError as exc:
                            raise CompanyTargetOperationError(str(exc), 500) from exc
                if old_id is not None:
                    # One registry write: a failed save restores the old target.
                    self.deleted_target_ids.add(old_id)
                    del self.company_targets.targets[old_id]
                    self._invalidate_target_scopes_locked(old_id)
                current = self.company_targets.register(CompanyTarget(
                    target_id=request.target_id, display_name=request.display_name,
                    host=request.host, port=request.port, tls_required=True,
                    tls_policy=request.tls_policy, approval_state="pending", created_at=now))
            current.dns_identity_snapshot = snapshot
            current.dns_snapshot_created_at = now
            current.tls_hostname = current.host
            current.approval_state = "approved"
            if current.approved_at is None:
                current.approved_at = now
            current.updated_at = now
            self._invalidate_target_scopes_locked(current.target_id)
            try:
                self._persist_registry_locked(previous)
            except RegistryError:
                if request.replaces is not None:
                    self._drop_access_quietly(request.target_id)
                raise
            if request.replaces is not None:
                self._drop_access_quietly(request.replaces[0])
            return current

    def _store_trust_bundle(self, data: bytes | None, digest: str) -> None:
        """Write a CA bundle as trust/<sha256>.pem (atomic). Content-addressed, so a
        good existing file is kept and a damaged one is replaced."""
        directory = self._trust_dir()
        if directory is None or data is None or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("trust_bundle_unavailable")
        try:
            self._load_trust_bundle(digest)
            return
        except ValueError:
            pass
        directory.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".trust-", suffix=".tmp", dir=str(directory))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, directory / f"{digest}.pem")
            temp_name = None
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

    def _load_trust_bundle(self, digest: str | None) -> bytes:
        """The stored bundle's bytes, only if they still hash to the approved digest."""
        directory = self._trust_dir()
        if directory is None or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("trust_bundle_unavailable")
        path = directory / f"{digest}.pem"
        try:
            if path.stat().st_size > MAX_CA_BUNDLE_BYTES:
                raise ValueError("trust_bundle_unavailable")
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError("trust_bundle_unavailable") from exc
        if len(data) > MAX_CA_BUNDLE_BYTES or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("trust_bundle_unavailable")
        return data

    def list_company_targets(self, *, approved_only: bool) -> list[dict[str, Any]]:
        with self.lock:
            targets = list(self.company_targets.targets.values())
            return [
                {
                    "target_id": target.target_id,
                    "display_name": target.display_name,
                    "mode": target.mode,
                    "host": target.host,
                    "port": target.port,
                    "approval_state": target.approval_state,
                }
                for target in targets
                if not approved_only or self.company_targets.is_approved(target.target_id)
            ]

    def is_company_target_approved(self, target_id: str) -> bool:
        return self.company_targets.is_approved(target_id)

    def get_company_target(self, target_id: str) -> CompanyTarget | None:
        return self.company_targets.get(target_id)

    # ------------------------------------------------------------------
    # Company MySQL logins are per request. The connector is not a credential
    # vault: there is no method here that stores, reads back, or deletes a
    # user's MySQL credentials (the desktop application's opt-in saved login
    # lives in release/company_profiles.py). Callers pass the request's username/password straight to
    # connect_company_target_mysql for one operation.
    # ------------------------------------------------------------------

    def company_login_binding(self, username: str) -> str:
        """Keyed fingerprint of a MySQL username, used only to partition discovery
        state between logins. It is not an authorization check: every operation
        still needs a valid session, an approved target, destination validation,
        and MySQL accepting the supplied credentials."""
        return hmac.new(self.login_binding_key, username.encode("utf-8"), hashlib.sha256).hexdigest()

    def validate_company_database_scope(
        self,
        target_id: str,
        database: str,
        *,
        session_token: str | None = None,
        login_binding: str | None = None,
    ) -> None:
        if not self.company_targets.is_approved(target_id):
            raise ValueError("company_target_not_approved")
        if not isinstance(database, str) or not database:
            raise ValueError("invalid_database")
        with self.lock:
            scope = self.company_database_scopes.get((target_id, session_token))
            scope = dict(scope) if scope is not None else None
        if scope is None or scope.get("session_token") != session_token:
            raise ValueError("company_database_scope_unavailable")
        bound_login = scope.get("login_binding")
        if bound_login is not None and not hmac.compare_digest(bound_login, login_binding or ""):
            # Discovery state from one MySQL login is never reusable by another.
            raise ValueError("company_database_scope_unavailable")
        if database not in scope.get("databases", []):
            raise ValueError("database_not_authorized")

    def discover_company_databases(
        self,
        target_id: str,
        *,
        username: str,
        password: str,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        target = self.company_targets.get(target_id)
        if target is None:
            raise CompanyTargetOperationError("unknown_company_target", 404)
        if not self.company_targets.is_approved(target_id):
            raise CompanyTargetOperationError("company_target_not_approved", 409)

        login_binding = self.company_login_binding(username)
        scope_key = (target_id, session_token)
        with self.lock:
            scope_version = self.company_scope_versions.get(target_id, 0)
            self.company_database_scopes.pop(scope_key, None)
        connection = None
        cursor = None
        try:
            destination = self.resolve_and_validate_approved_company_target(
                target_id)
            connection = self.connect_company_target_mysql(
                destination,
                username=username,
                password=password,
                connect_timeout=3,
                tls_hostname=target.tls_hostname or target.host,
                tls_ca_path=self.company_tls_ca_path,
            )
            cursor = connection.cursor()
            cursor.execute("SHOW DATABASES")
            raw_rows = cursor.fetchmany(MAX_DISCOVERED_DATABASES + 1)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("database_discovery_failed") from exc
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

        if len(raw_rows) > MAX_DISCOVERED_DATABASES:
            rows = raw_rows[:MAX_DISCOVERED_DATABASES]
            complete = False
        else:
            rows = raw_rows
            complete = True

        databases = []
        seen_databases: set[str] = set()
        for row in rows:
            if isinstance(row, Mapping):
                value = next(iter(row.values()), None)
            elif isinstance(row, (tuple, list)) and row:
                value = row[0]
            else:
                raise ValueError("database_discovery_failed")
            if (
                not isinstance(value, str)
                or not value
                or len(value.encode("utf-8")) > 64
                or any(ord(character) < 32 or ord(character) == 127 for character in value)
            ):
                raise ValueError("database_discovery_failed")
            if value not in seen_databases:
                databases.append(value)
                seen_databases.add(value)

        with self.lock:
            if (
                self.company_scope_versions.get(target_id, 0) != scope_version
                or not self.company_targets.is_approved(target_id)
                or (session_token is not None and session_token not in self.sessions)
            ):
                raise ValueError("company_database_scope_stale")
            self.company_database_scopes[scope_key] = {
                "databases": databases,
                "complete": complete,
                "session_token": session_token,
                "login_binding": login_binding,
            }

        return {
            "status": "limited" if not complete else "success",
            "target_id": target_id,
            "databases": databases,
            "complete": complete,
        }

    def execute_company_explain(
        self,
        target_id: str,
        operation: str,
        database: str,
        table: str,
        *,
        username: str,
        password: str,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        if not self.company_targets.is_approved(target_id):
            raise ValueError("company_target_not_approved")
        self._validate_mysql_identifier(database, field_name="database")
        self._validate_mysql_identifier(table, field_name="table")
        self.validate_company_database_scope(
            target_id, database, session_token=session_token,
            login_binding=self.company_login_binding(username))
        scope = {"database": database, "table": table}
        explain_sql = self.build_bounded_explain_sql(
            target_id=target_id, operation=operation, scope=scope)
        sql_digest = hashlib.sha256(explain_sql.encode("utf-8")).hexdigest()
        return self.execute_bounded_explain_statement(
            target_id=target_id,
            operation=operation,
            scope=scope,
            sql_digest=sql_digest,
            username=username,
            password=password,
            database=database,
        )

    def find_approved_company_target_by_host_port(self, host: str, port: int) -> CompanyTarget | None:
        if not isinstance(host, str) or not host.strip():
            return None
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            return None

        normalized_host = host.strip().lower()
        for target in self.company_targets.targets.values():
            if target.port != port:
                continue
            if target.host.strip().lower() != normalized_host:
                continue
            if self.company_targets.is_approved(target.target_id):
                return target
        return None

    def resolve_approved_company_target_for_hostname_and_port(self, host: str, port: int) -> CompanyTargetDestination:
        target = self.find_approved_company_target_by_host_port(host, port)
        if target is None:
            raise ValueError("company_target_not_approved")
        return self.resolve_and_validate_approved_company_target(target.target_id)

    def resolve_and_validate_approved_company_target(self, target_id: str) -> CompanyTargetDestination:
        target = self.company_targets.get(target_id)
        state_before = target.approval_state if target is not None else None
        try:
            return self._resolve_and_validate_approved_company_target(target_id)
        finally:
            # Destination validation may downgrade a target to needs_reapproval.
            # Persist that fail-closed state so a restart cannot silently undo it.
            if (
                target is not None
                and self.registry_store is not None
                and self.company_targets.get(target_id) is target
                and target.approval_state != state_before
            ):
                with self.lock:
                    try:
                        self.registry_store.save(
                            self.company_targets.targets, self.deleted_target_ids, now=self._now())
                    except RegistryError:
                        logger.warning("target registry write failed after approval downgrade")

    def _resolve_and_validate_approved_company_target(self, target_id: str) -> CompanyTargetDestination:
        target = self.company_targets.get(target_id)
        if target is None:
            raise ValueError("target_not_found")
        if target.approval_state == "approved" and target.dns_identity_snapshot is None:
            target.approval_state = "needs_reapproval"
            with self.lock:
                self._invalidate_target_scopes_locked(target_id)
        if target.approval_state != "approved":
            if target.approval_state == "needs_reapproval":
                raise ValueError("target_needs_reapproval")
            raise ValueError("target_not_approved")
        if not isinstance(target.dns_identity_snapshot, dict):
            target.approval_state = "needs_reapproval"
            raise ValueError("target_needs_reapproval")

        approved_addresses = target.dns_identity_snapshot.get("addresses")
        if not isinstance(approved_addresses, list) or not approved_addresses:
            target.approval_state = "needs_reapproval"
            raise ValueError("target_needs_reapproval")

        normalized_approved: list[str] = []
        for raw_ip in approved_addresses:
            if not isinstance(raw_ip, str):
                target.approval_state = "needs_reapproval"
                raise ValueError("dns_result_invalid")
            try:
                ip_obj = ipaddress.ip_address(raw_ip)
            except ValueError as exc:
                target.approval_state = "needs_reapproval"
                raise ValueError("dns_result_invalid") from exc
            if _is_unsafe_company_destination_ip(ip_obj, host=target.host):
                target.approval_state = "needs_reapproval"
                raise ValueError("unsafe_destination")
            normalized_approved.append(str(ip_obj))

        if not normalized_approved:
            target.approval_state = "needs_reapproval"
            raise ValueError("dns_result_invalid")

        try:
            infos = socket.getaddrinfo(
                target.host, None, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError("dns_resolution_failed") from exc

        current_addresses: list[str] = []
        for _, _, _, _, sockaddr in infos:
            if not sockaddr:
                continue
            ip_text = sockaddr[0]
            try:
                ip_obj = ipaddress.ip_address(ip_text)
            except ValueError as exc:
                raise ValueError("dns_result_invalid") from exc
            if _is_unsafe_company_destination_ip(ip_obj, host=target.host):
                raise ValueError("unsafe_destination")
            current_addresses.append(str(ip_obj))

        if not current_addresses:
            raise ValueError("dns_result_invalid")

        normalized_current = sorted(set(current_addresses))
        normalized_approved_sorted = sorted(set(normalized_approved))
        if normalized_current != normalized_approved_sorted:
            raise ValueError("dns_identity_mismatch")

        selected_ip = current_addresses[0]
        ip_obj = ipaddress.ip_address(selected_ip)
        return CompanyTargetDestination(
            hostname=target.host,
            validated_ip=selected_ip,
            address_family=socket.AF_INET if ip_obj.version == 4 else socket.AF_INET6,
            port=target.port,
            target_id=target_id,
        )

    def _company_tls_context(self, tls_policy: str | None, *, ca_path: str | None = None,
                             target_id: str | None = None,
                             profile: Profile | None = None) -> ssl.SSLContext:
        """The verified TLS context for one target's trust policy.

        Any unknown policy, missing CA, changed bundle or empty store fails closed:
        there is no fallback to another trust source, to unverified TLS or to
        plaintext. The context is passed to PyMySQL as an ``ssl.SSLContext`` (its
        supported API; a dict without a CA would disable verification there).
        """
        try:
            kind, digest = parse_tls_policy(tls_policy)
            if kind == TLS_POLICY_CONFIGURED:
                resolved_ca = ca_path if ca_path is not None else self.company_tls_ca_path
                if resolved_ca is None or not str(resolved_ca).strip():
                    raise ValueError("tls_ca_not_configured")
                context = ssl.create_default_context(cafile=str(resolved_ca))
            elif kind == TLS_POLICY_SYSTEM:
                context = _system_trust_context()
            else:
                # The bytes loaded are the bytes whose hash was just checked.
                context = ssl.create_default_context(cadata=self._load_trust_bundle(digest).decode("ascii"))
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            if context.minimum_version < ssl.TLSVersion.TLSv1_2:
                context.minimum_version = ssl.TLSVersion.TLSv1_2
            # Kept as before: PyMySQL cleared VERIFY_X509_STRICT on the contexts it
            # built for the connector. Enabling it is a separate decision that needs
            # evidence from real server certificate chains.
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        except (ValueError, OSError) as exc:  # ssl.SSLError is an OSError
            raise ValueError(COMPANY_CONNECTION_FAILED) from exc
        self._load_client_certificate(context, target_id, profile)
        return context

    def connect_company_target_mysql(
        self,
        destination: CompanyTargetDestination,
        *,
        username: str,
        password: str,
        database: str | None = None,
        connect_timeout: int = 3,
        tls_hostname: str | None = None,
        tls_ca_path: str | None = None,
    ):
        if not isinstance(destination, CompanyTargetDestination):
            raise ValueError("database_connection_failed")
        connect_timeout = self.connect_timeouts.get(destination.target_id, connect_timeout)
        if not isinstance(connect_timeout, int) or connect_timeout <= 0:
            raise ValueError("database_connection_failed")

        sock = None
        connection = None
        # Only failures of the TCP connect and of the MySQL handshake (TLS, login) are
        # classified; configuration and read-only failures keep the generic code.
        network_step = False
        try:
            tls_host = (tls_hostname or destination.hostname).strip()
            if tls_host != destination.hostname:
                raise ValueError("database_connection_failed")
            # The trust policy comes from the approved target in the registry.
            tls_policy = bound = profile = None
            if destination.target_id is not None:
                bound = self.company_targets.get(destination.target_id)
                if bound is None or bound.host != destination.hostname:
                    raise ValueError("database_connection_failed")
                tls_policy = bound.tls_policy
                # Read once: the whole connection uses this one profile.
                profile = self.active_profile(destination.target_id)
                if profile is not None and profile.timeout:
                    connect_timeout = profile.timeout
            tls_context = self._company_tls_context(
                tls_policy, ca_path=tls_ca_path, target_id=destination.target_id, profile=profile)
            _require_verified_tls(tls_context)
            password = self._login_password(profile, bound, username, password)
            network_step = True
            sock = self._open_transport(destination, profile, connect_timeout)
            network_step = False

            connection = pymysql.connect(
                host=tls_host,
                port=destination.port,
                user=username,
                password=password,
                database=database,
                connect_timeout=connect_timeout,
                read_timeout=connect_timeout,
                write_timeout=connect_timeout,
                autocommit=True,
                charset="utf8mb4",
                defer_connect=True,
                # Unbuffered (bounded fetchmany stays streaming) and dict rows: the
                # shared backend evidence/metadata collectors expect the same
                # dictionary-row contract as local validation's DictCursor.
                cursorclass=pymysql.cursors.SSDictCursor,
                ssl=tls_context,
            )
            # PyMySQL 1.2.x keeps a given SSLContext as is and then requires TLS. Its
            # other mode (no ssl argument) allows unverified TLS or plaintext; refuse
            # anything but our context in required mode. Test doubles lack these.
            if (getattr(connection, "ctx", tls_context) is not tls_context
                    or getattr(connection, "_ssl_required", True) is not True):
                raise ValueError("database_connection_failed")
            _require_verified_tls(tls_context)
            network_step = True
            connection.connect(sock=sock)
            network_step = False
            return self.require_read_only_session(connection)
        except Exception as exc:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            if isinstance(exc, AccessError):
                code = str(exc)
            else:
                code = classify_company_connection_error(exc) if network_step else COMPANY_CONNECTION_FAILED
            raise ValueError(code) from exc

    def probe_company_target(self, target_id: str, *, username: str, password: str) -> dict[str, Any]:
        """Sign in to an approved target and close, without sending any SQL statement.

        The destination, DNS, TLS and certificate checks are the ones every company
        connection uses. Each stage is reported as passed only when it completed.
        Success shows that the server accepted the login over verified TLS, nothing
        about databases, privileges or read-only enforcement.
        """
        passed: list[str] = []
        stages = list(PROBE_STAGES)

        def result(code: str | None, failed: str | None = None, tls_version: str | None = None) -> dict[str, Any]:
            return {
                "ok": code is None, "code": code, "tls_version": tls_version,
                "stages": [{"stage": stage, "status": "passed" if stage in passed
                            else "failed" if stage == failed else "not_reached"} for stage in stages],
            }

        try:
            destination = self.resolve_and_validate_approved_company_target(target_id)
        except (CompanyTargetOperationError, ValueError) as exc:
            code = str(getattr(exc, "code", exc))
            return result(code if code in COMPANY_CONNECTION_ERROR_CODES else COMPANY_CONNECTION_FAILED, "dns")
        passed.append("dns")
        timeout = self.connect_timeouts.get(target_id, 3)
        sock = connection = None
        stage = "trust"
        try:
            target = self.company_targets.get(target_id)
            if target is None or target.host != destination.hostname:
                return result("target_not_approved", "trust")
            profile = self.active_profile(target_id)
            if profile is not None:
                timeout = profile.timeout or timeout
                extra = (["token"] if profile.auth != AUTH_PASSWORD else []) + (
                    ["ssh_host", "ssh_auth"] if profile.ssh else [])
                stages[2:2] = extra
            context = self._company_tls_context(
                target.tls_policy, ca_path=self.company_tls_ca_path, target_id=target_id, profile=profile)
            _require_verified_tls(context)
            passed.append("trust")
            if "token" in stages:
                stage = "token"
            password = self._login_password(profile, target, username, password)
            if "token" in stages:
                passed.append("token")
            stage = "ssh_host" if "ssh_host" in stages else "tcp"

            def host_verified() -> None:
                nonlocal stage
                passed.append("ssh_host")
                stage = "ssh_auth"

            try:
                sock = self._open_transport(destination, profile, timeout, host_verified)
            except AccessError as exc:
                if str(exc) == "ssh_forward_failed":
                    passed.append("ssh_auth")
                    stage = "tcp"
                raise
            if "ssh_auth" in stages:
                passed.append("ssh_auth")
            passed.append("tcp")
            stage = "handshake"
            connection = _ProbeConnection(
                host=destination.hostname, port=destination.port, user=username, password=password,
                connect_timeout=timeout, read_timeout=timeout, write_timeout=timeout, autocommit=None,
                charset="utf8mb4", defer_connect=True, ssl=context)
            if (getattr(connection, "ctx", None) is not context
                    or getattr(connection, "_ssl_required", None) is not True):
                return result(COMPANY_CONNECTION_FAILED, "tls")
            connection.connect(sock=sock)
            if connection.tls_version is None:
                return result(COMPANY_CONNECTION_FAILED, "tls")
            passed.extend(("handshake", "tls", "authentication"))
            return result(None, tls_version=connection.tls_version)
        except Exception as exc:
            if isinstance(exc, AccessError):
                code = str(exc)
            else:
                code = classify_company_connection_error(exc) if stage != "trust" else COMPANY_CONNECTION_FAILED
            if connection is not None:
                if connection.greeted:
                    passed.append("handshake")
                    stage = "tls"
                    if connection.tls_version is not None:
                        passed.append("tls")
                        stage = "authentication"
                elif code.startswith("tls_"):
                    stage = "tls"
            return result(code, stage)
        finally:
            for item in (connection, sock):
                if item is not None:
                    try:
                        item.close()
                    except Exception:
                        pass

    def connect_company_target(self, destination: CompanyTargetDestination, *args, **kwargs):
        return self.connect_company_target_mysql(destination, *args, **kwargs)

    def shutdown(self) -> None:
        with self.lock:
            self.pairing_tokens.clear()
            self.sessions.clear()
            self.target_requests.clear()
            self.company_database_scopes.clear()
            self.failed_pairing_attempts.clear()
            self.deleted_target_ids.clear()
            self.company_targets.targets.clear()
            self.access = {}
            self.access_secrets.clear()
        ssh_tunnel.close_all()


def _safe_json_error(message: str, *, status_code: int, error_code: str | None = None) -> dict[str, Any]:
    payload = {"status": "error", "message": message}
    if error_code:
        payload["error_code"] = error_code
    return payload


COMPANY_CONNECTION_FAILED = "database_connection_failed"

# MySQL error numbers (8.0 and 8.4 server and client error references) that identify
# a company connection failure reliably. Anything else keeps the generic code.
_COMPANY_MYSQL_ERRNO_CODES = {
    1045: "auth_failed",               # ER_ACCESS_DENIED_ERROR
    1862: "password_expired",          # ER_MUST_CHANGE_PASSWORD_LOGIN
    1820: "password_expired",          # ER_MUST_CHANGE_PASSWORD (sandbox mode)
    3118: "account_locked",            # ER_ACCOUNT_HAS_BEEN_LOCKED (ACCOUNT LOCK)
    3955: "account_locked",            # ..._BLOCKED_BY_PASSWORD_LOCK (failed logins)
    1130: "host_not_allowed",          # ER_HOST_NOT_PRIVILEGED
    1129: "host_blocked",              # ER_HOST_IS_BLOCKED (max_connect_errors)
    1251: "auth_method_unsupported",   # ER_NOT_SUPPORTED_AUTH_MODE
    2059: "auth_method_unsupported",   # CR_AUTH_PLUGIN_CANNOT_LOAD
    1040: "connection_limit_reached",  # ER_CON_COUNT_ERROR
    1203: "connection_limit_reached",  # ER_TOO_MANY_USER_CONNECTIONS
    1226: "connection_limit_reached",  # ER_USER_LIMIT_REACHED
    # PyMySQL raises 2026 only when TLS is required and the server does not offer it.
    2026: "tls_not_offered",           # CR_SSL_CONNECTION_ERROR
}
_COMPANY_MYSQL_NETWORK_ERRNOS = frozenset({2003, 2006, 2013})

# Stable codes the browser may receive for a company connection failure, on discovery
# as well as validation: the classified codes plus the destination checks.
# Refusals from a connection profile: SSH, tokens, client certificates.
ACCESS_ERROR_CODES = frozenset({
    "ssh_timeout", "ssh_unreachable", "ssh_handshake_failed", "ssh_host_key_mismatch",
    "ssh_auth_failed", "ssh_secret_required", "ssh_passphrase_required", "ssh_key_invalid",
    "ssh_key_unavailable", "ssh_certificate_invalid", "ssh_agent_unavailable",
    "ssh_agent_key_not_found", "ssh_forward_failed", "ssh_dns_failed", "ssh_dns_identity_mismatch",
    "aws_cli_not_found", "azure_cli_not_found", "cloud_login_required", "token_timeout",
    "token_unavailable", "password_required", "password_not_used", "profile_username_mismatch",
    "client_certificate_expired", "client_certificate_unusable", "invalid_file_path",
    "network_file_path", "connection_profiles_unavailable", "profile_destination_mismatch",
})

COMPANY_CONNECTION_ERROR_CODES = frozenset({
    *ACCESS_ERROR_CODES,
    *_COMPANY_MYSQL_ERRNO_CODES.values(),
    "tls_verification_failed", "tls_handshake_failed",
    "network_timeout", "connection_refused", "unreachable",
    "dns_resolution_failed", "dns_result_invalid", "unsafe_destination",
    "dns_identity_mismatch", "target_needs_reapproval", "target_not_approved",
})


def _bounded_exception_chain(exc: BaseException, limit: int = 8) -> list[BaseException]:
    """The exception, then what it wraps: PyMySQL's original_exception, else __cause__,
    else __context__. Bounded and cycle-safe."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < limit and all(current is not seen for seen in chain):
        chain.append(current)
        wrapped = getattr(current, "original_exception", None)
        if not isinstance(wrapped, BaseException):
            wrapped = current.__cause__ or current.__context__
        current = wrapped
    return chain


def classify_company_connection_error(exc: BaseException) -> str:
    """Map a failed company connection attempt to a stable, non-sensitive code.

    Uses exception types and MySQL error numbers only, never message text (which
    carries the host, IP and user). TLS is checked first: PyMySQL wraps every
    OSError raised while connecting, certificate failures included, as error 2003.
    """
    chain = _bounded_exception_chain(exc)
    for item in chain:
        if isinstance(item, ssl.SSLCertVerificationError):
            return "tls_verification_failed"
        if isinstance(item, ssl.SSLError):
            return "tls_handshake_failed"
    number = next((mysql_errno(item) for item in chain if isinstance(item, pymysql.MySQLError)), None)
    if number in _COMPANY_MYSQL_ERRNO_CODES:
        return _COMPANY_MYSQL_ERRNO_CODES[number]
    for item in chain:
        if isinstance(item, TimeoutError):
            return "network_timeout"
        if isinstance(item, ConnectionRefusedError):
            return "connection_refused"
    if number in _COMPANY_MYSQL_NETWORK_ERRNOS or any(isinstance(item, OSError) for item in chain):
        return "unreachable"
    return COMPANY_CONNECTION_FAILED


_PEM_BEGIN_RE = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----")


def validate_ca_bundle(pem: Any) -> bytes:
    """Return the bundle's bytes if it is PEM CA certificates only, else raise."""
    if not isinstance(pem, str) or not pem.isascii():
        raise ValueError("invalid_ca_bundle")
    data = pem.encode("ascii")
    if len(data) > MAX_CA_BUNDLE_BYTES:
        raise ValueError("ca_bundle_too_large")
    if "PRIVATE KEY" in pem:
        raise ValueError("ca_bundle_contains_private_key")
    labels = _PEM_BEGIN_RE.findall(pem)
    if not labels or any(label != "CERTIFICATE" for label in labels) \
            or pem.count("-----END CERTIFICATE-----") != len(labels):
        raise ValueError("invalid_ca_bundle")
    try:
        context = ssl.create_default_context(cadata=pem)
    except (ssl.SSLError, ValueError) as exc:
        raise ValueError("invalid_ca_bundle") from exc
    if context.cert_store_stats().get("x509_ca", 0) < 1:
        raise ValueError("ca_bundle_has_no_ca_certificate")
    return data


SYSTEM_TRUST_PLATFORM = "win32"


MAX_CLIENT_CERT_BYTES = 64 * 1024


def check_certificate_dates(path: str) -> None:
    """Refuse an expired or not yet valid client certificate with a clear reason, before
    the server refuses it with a vague one."""
    with open(path, "rb") as handle:
        data = handle.read(MAX_CLIENT_CERT_BYTES + 1)
    if len(data) > MAX_CLIENT_CERT_BYTES:
        raise AccessError("client_certificate_unusable")
    certificate = x509.load_pem_x509_certificate(data)
    now = datetime.datetime.now(datetime.timezone.utc)
    if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
        raise AccessError("client_certificate_expired")


def _system_trust_context() -> ssl.SSLContext:
    """The Windows CA and ROOT stores (Python loads them when no CA file is given).
    Other platforms are not supported yet; an empty store is refused."""
    if sys.platform != SYSTEM_TRUST_PLATFORM:
        raise ValueError("trust_policy_unsupported")
    context = ssl.create_default_context()
    if not context.get_ca_certs():
        raise ValueError("trust_store_unavailable")
    return context


def _require_verified_tls(context: Any) -> None:
    """The properties every company TLS context must have, checked before use."""
    if (
        not isinstance(context, ssl.SSLContext)
        or context.verify_mode != ssl.CERT_REQUIRED
        or context.check_hostname is not True
        or context.minimum_version < ssl.TLSVersion.TLSv1_2
    ):
        raise ValueError(COMPANY_CONNECTION_FAILED)


def _normalize_approval_code(value: str) -> str:
    # Crockford base32 reading rules: case-insensitive, separators ignored, O = 0, I/L = 1.
    text = value.upper().replace("-", "").replace(" ", "")
    return text.translate(str.maketrans("OIL", "011"))


def _ca_subjects(data: bytes, limit: int = 5) -> tuple[int, list[str]]:
    certificates = ssl.create_default_context(cadata=data.decode("ascii")).get_ca_certs()
    subjects = []
    for certificate in certificates[:limit]:
        parts = [f"{key}={value}" for rdn in certificate.get("subject", ())
                 for key, value in rdn if key in {"commonName", "organizationName"}]
        subjects.append(", ".join(parts) or "(no common name)")
    return len(certificates), subjects


def format_target_request_block(request: PendingTargetRequest, *, trust: str,
                                previous_addresses: list[str] | None = None) -> str:
    """The console text for one request. Every value is escaped (console_text)."""
    rule = "=" * 70
    title = "TARGET APPROVAL REQUEST FROM THE VALIDATOR PAGE"
    if request.reapproval:
        title += " (RE-APPROVAL)"
    lines = [
        "", rule, title,
        "  name       : " + console_text(request.display_name),
        "  host       : " + console_text(request.host),
        "  port       : " + console_text(request.port),
        "  addresses  : " + console_text(", ".join(request.addresses)),
    ]
    if previous_addresses is not None:
        lines.append("  previously : " + console_text(", ".join(previous_addresses)))
    lines += [
        "  TLS trust  : " + trust,
        "",
        "  Approval code (single use, expires in %d seconds):" % TARGET_REQUEST_TTL_SECONDS,
        "",
        "      " + console_text(request.code[:4] + "-" + request.code[4:]),
        "",
        "  Enter it in the page only if every line above is what you asked for.",
        "  Otherwise ignore it: the request expires on its own.",
        rule, "",
    ]
    return "\n".join(lines)


_COMPANY_VALIDATE_PATH_RE = re.compile(r"^/company/targets/[^/]+/validate$")
_COMPANY_MAP_PATH_RE = re.compile(r"^/company/targets/[^/]+/consequence-map$")


def _payload_limit_for(runtime: "ConnectorRuntime", method: str, path: str) -> int:
    """Body-size limit per route: remote validation carries SQL, everything else is small."""
    if method.upper() == "POST" and (_COMPANY_VALIDATE_PATH_RE.fullmatch(path or "")
                                     or _COMPANY_MAP_PATH_RE.fullmatch(path or "")):
        return max(runtime.max_payload_bytes, MAX_COMPANY_VALIDATE_PAYLOAD_BYTES)
    if method.upper() == "POST" and path == "/company/target-requests":
        # Room for an optional CA bundle (public certificates only).
        return max(runtime.max_payload_bytes, MAX_TARGET_REQUEST_PAYLOAD_BYTES)
    return runtime.max_payload_bytes


async def _read_bounded_json(request: Request, limit: int, error_code: str) -> Any:
    """Read the body enforcing the limit even without a Content-Length header."""
    content_type = request.headers.get("content-type", "")
    if "application/json" not in content_type.lower():
        raise HTTPException(status_code=415, detail=_safe_json_error(
            "unsupported_media_type", status_code=415, error_code="unsupported_media_type"))
    received = bytearray()
    try:
        async for chunk in request.stream():
            received.extend(chunk)
            if len(received) > limit:
                raise HTTPException(status_code=413, detail=_safe_json_error(
                    "request_too_large", status_code=413, error_code="request_too_large"))
        return json.loads(bytes(received))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail=_safe_json_error(
            error_code, status_code=400, error_code=error_code))


def _registry_unavailable() -> HTTPException:
    return HTTPException(status_code=500, detail=_safe_json_error(
        "target_registry_unavailable", status_code=500, error_code="target_registry_unavailable"))


def _target_summary(target: CompanyTarget) -> dict[str, Any]:
    return {
        "target_id": target.target_id,
        "display_name": target.display_name,
        "mode": target.mode,
        "host": target.host,
        "port": target.port,
        "approval_state": target.approval_state,
    }


def validate_database_target(host: str, port: int) -> tuple[str, int]:
    if not isinstance(host, str):
        raise ValueError("database_target_not_allowed")

    normalized = host.strip().lower()
    if normalized in {"localhost", "127.0.0.1"}:
        if port != 3306:
            raise ValueError("database_target_not_allowed")
        return "127.0.0.1", 3306

    raise ValueError("database_target_not_allowed")


def _is_unsafe_company_destination_ip(ip_obj: ipaddress._BaseAddress, *, host: str | None = None) -> bool:
    return (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj.is_reserved
    )


def validate_company_dns_identity(host: str) -> str:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("company_dns_validation_failed") from exc
    if not infos:
        raise ValueError("company_dns_validation_failed")

    resolved_ips: list[str] = []
    for _, _, _, _, sockaddr in infos:
        if not sockaddr:
            continue
        ip_text = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise ValueError("company_dns_validation_failed") from exc

        if _is_unsafe_company_destination_ip(ip, host=host):
            raise ValueError("company_target_address_not_allowed")

        resolved_ips.append(str(ip))

    if not resolved_ips:
        raise ValueError("company_dns_validation_failed")

    return sorted(set(resolved_ips))[0]


def build_company_dns_identity_snapshot(host: str) -> dict[str, Any]:
    if not isinstance(host, str):
        raise ValueError("invalid_company_target_host")

    normalized_host = host.strip().lower()
    if not normalized_host:
        raise ValueError("invalid_company_target_host")

    try:
        infos = socket.getaddrinfo(
            normalized_host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("company_dns_validation_failed") from exc

    if not infos:
        raise ValueError("company_dns_validation_failed")

    normalized_ips: list[str] = []
    for _, _, _, _, sockaddr in infos:
        if not sockaddr:
            continue
        ip_text = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise ValueError("company_dns_validation_failed") from exc

        if _is_unsafe_company_destination_ip(ip, host=normalized_host):
            raise ValueError("company_target_address_not_allowed")

        normalized_ips.append(str(ip))

    if not normalized_ips:
        raise ValueError("company_dns_validation_failed")

    deduped = sorted(set(normalized_ips))
    return {
        "host": normalized_host,
        "port": 3306,
        "addresses": deduped,
        "address_family": "ipv4" if all(ipaddress.ip_address(addr).version == 4 for addr in deduped) else "ipv6",
        "resolved_at": time.time(),
        "tls_hostname": normalized_host,
    }


def create_app(*, runtime: ConnectorRuntime | None = None) -> FastAPI:
    runtime = runtime or ConnectorRuntime()
    app = FastAPI(title="MySQL DBA Validator Local Connector",
                  version=CONNECTOR_VERSION)
    app.state.connector = runtime

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_: Request, exc: HTTPException):
        detail = exc.detail
        if isinstance(detail, dict):
            payload = dict(detail)
        else:
            payload = {"status": "error", "message": str(detail)}
        if "error_code" not in payload:
            payload["error_code"] = "request_failed"
        return JSONResponse(status_code=exc.status_code, content=payload)

    @app.middleware("http")
    async def enforce_origin_and_limits(request: Request, call_next):
        if request.method not in {"GET", "POST", "OPTIONS", "DELETE"}:
            return JSONResponse(
                status_code=405,
                content=_safe_json_error(
                    "method_not_allowed", status_code=405, error_code="method_not_allowed"),
            )

        allowed_paths = {"/health", "/pair",
                         "/unpair", "/db/test", "/company/targets", *TARGET_REQUEST_PATHS}
        path = request.url.path
        if path not in allowed_paths and not path.startswith("/company/targets/"):
            return JSONResponse(
                status_code=404,
                content=_safe_json_error(
                    "not_found", status_code=404, error_code="not_found"),
            )

        if request.method == "OPTIONS":
            return await call_next(request)

        if path in allowed_paths or path.startswith("/company/targets/"):
            if request.method == "GET" and path == "/health":
                origin = request.headers.get("Origin")
                if origin and not runtime.validate_origin(origin):
                    return JSONResponse(
                        status_code=401,
                        content=_safe_json_error(
                            "invalid_origin", status_code=401, error_code="invalid_origin"),
                    )
                if not origin:
                    return await call_next(request)
            else:
                origin = request.headers.get("Origin")
                if not runtime.validate_origin(origin):
                    return JSONResponse(
                        status_code=401,
                        content=_safe_json_error(
                            "invalid_origin", status_code=401, error_code="invalid_origin"),
                    )

        # Central least-privilege gate: a browser-scoped session may only reach the
        # explicitly allowlisted routes. Unknown/expired tokens fall through so the
        # route's own session validation returns its normal 401.
        bearer = request.headers.get("Authorization", "")
        presented_session = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        if runtime.session_scope(presented_session) == SESSION_SCOPE_BROWSER and not browser_session_route_allowed(request.method, path):
            logger.info("session rejected: insufficient scope")
            return JSONResponse(
                status_code=403,
                content=_safe_json_error(
                    "insufficient_session_scope", status_code=403, error_code="insufficient_session_scope"),
            )

        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > _payload_limit_for(runtime, request.method, path):
                    return JSONResponse(
                        status_code=413,
                        content=_safe_json_error(
                            "request_too_large", status_code=413, error_code="request_too_large"),
                    )
            except ValueError:
                pass

        return await call_next(request)

    # Added after the enforcement middleware so CORS is the outer layer: the
    # enforcement layer's own 401/403/404/413 responses then carry CORS headers
    # (for allowed origins only), so a real browser can read the error code instead
    # of seeing an opaque network failure. Enforcement itself is unchanged.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(runtime.allowed_origins),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "Origin"],
        allow_credentials=False,
    )
    # Added last, so it is the outermost layer: nothing else runs for a foreign Host.
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(CONNECTOR_ALLOWED_HOSTS),
        www_redirect=False,
    )

    @app.get("/health")
    async def health(request: Request):
        origin = request.headers.get("Origin")
        if origin and not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))
        bearer = request.headers.get("Authorization", "")
        if bearer:
            session_token = bearer.replace("Bearer ", "", 1).strip()
            valid, reason = runtime.validate_session(session_token, origin)
            if not valid:
                raise HTTPException(status_code=401, detail=_safe_json_error(
                    reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))
        return {
            "status": "ok",
            "connector": "mysql-dba-validator-local-connector",
            "version": CONNECTOR_VERSION,
            "protocol": "connector-v1",
            "loopback_only": True,
            "database_capabilities": runtime.database_capabilities,
        }

    @app.post("/pair")
    async def pair(request: Request):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        if runtime.is_pairing_rate_limited():
            logger.info("pairing rate limited")
            raise HTTPException(status_code=429, detail=_safe_json_error(
                "pairing_rate_limited", status_code=429, error_code="pairing_rate_limited"))

        content_type = request.headers.get("content-type", "")
        if "application/json" not in content_type.lower():
            raise HTTPException(status_code=415, detail=_safe_json_error(
                "unsupported_media_type", status_code=415, error_code="unsupported_media_type"))

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_pairing_request", status_code=400, error_code="invalid_pairing_request"))

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_pairing_request", status_code=400, error_code="invalid_pairing_request"))

        if len(str(body)) > runtime.max_payload_bytes:
            raise HTTPException(status_code=413, detail=_safe_json_error(
                "request_too_large", status_code=413, error_code="request_too_large"))

        try:
            payload = PairingRequest.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_pairing_request", status_code=400, error_code="invalid_pairing_request"))

        token = payload.pairing_token
        if token not in runtime.pairing_tokens:
            runtime.record_failed_pairing_attempt()
            logger.info("pairing rejected: invalid pairing token")
            raise HTTPException(status_code=403, detail=_safe_json_error(
                "invalid_pairing_token", status_code=403, error_code="invalid_pairing_token"))

        record = runtime.pairing_tokens[token]
        if record.expires_at <= runtime._now():
            del runtime.pairing_tokens[token]
            runtime.record_failed_pairing_attempt()
            logger.info("pairing rejected: expired pairing token")
            raise HTTPException(status_code=403, detail=_safe_json_error(
                "pairing_expired", status_code=403, error_code="pairing_expired"))
        if record.used:
            runtime.record_failed_pairing_attempt()
            logger.info("pairing rejected: already used pairing token")
            raise HTTPException(status_code=403, detail=_safe_json_error(
                "pairing_already_used", status_code=403, error_code="pairing_already_used"))

        session_token = runtime.create_session_for_pairing_token(token, origin)
        if session_token is None:
            runtime.record_failed_pairing_attempt()
            logger.info("pairing rejected: invalid pairing token")
            raise HTTPException(status_code=403, detail=_safe_json_error(
                "invalid_pairing_token", status_code=403, error_code="invalid_pairing_token"))

        logger.info("pairing succeeded")
        return {
            "status": "paired",
            "session_token": session_token,
            "expires_in_seconds": runtime.session_ttl_seconds,
            "scope": runtime.session_scope(session_token),
        }

    @app.post("/unpair")
    async def unpair(request: Request):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        if not runtime.unpair_session(session_token):
            logger.info("session rejected")
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_session", status_code=401, error_code="invalid_session"))

        logger.info("session removed")
        return {"status": "unpaired"}

    @app.post("/company/targets")
    async def register_company_target(request: Request):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        content_type = request.headers.get("content-type", "")
        if "application/json" not in content_type.lower():
            raise HTTPException(status_code=415, detail=_safe_json_error(
                "unsupported_media_type", status_code=415, error_code="unsupported_media_type"))

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_target_request", status_code=400, error_code="invalid_company_target_request"))

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_target_request", status_code=400, error_code="invalid_company_target_request"))

        if len(str(body)) > runtime.max_payload_bytes:
            raise HTTPException(status_code=413, detail=_safe_json_error(
                "request_too_large", status_code=413, error_code="request_too_large"))

        try:
            payload = CompanyTargetRegistrationRequest.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_target_request", status_code=400, error_code="invalid_company_target_request"))

        target = CompanyTarget(
            target_id=payload.target_id,
            display_name=payload.display_name,
            mode=payload.mode,
            host=payload.host,
            port=payload.port,
            tls_required=True,
            approval_state=payload.approval_state or "pending",
        )

        try:
            validated = runtime.register_company_target(target)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                str(exc), status_code=400, error_code=str(exc))) from exc
        except RegistryError as exc:
            raise _registry_unavailable() from exc

        return JSONResponse(
            status_code=201,
            content={
                "status": "registered",
                "target": {
                    "target_id": validated.target_id,
                    "display_name": validated.display_name,
                    "mode": validated.mode,
                    "host": validated.host,
                    "port": validated.port,
                    "approval_state": validated.approval_state,
                },
            },
        )

    @app.get("/company/targets")
    async def list_company_targets(request: Request):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        # Browser sessions only ever see targets they are allowed to use.
        approved_only = runtime.session_scope(session_token) == SESSION_SCOPE_BROWSER
        return {"status": "ok", "targets": runtime.list_company_targets(approved_only=approved_only)}

    @app.post("/company/targets/{target_id}/approve")
    async def approve_company_target(request: Request, target_id: str):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        try:
            target = runtime.approve_company_target(target_id)
        except CompanyTargetOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=_safe_json_error(
                exc.code, status_code=exc.status_code, error_code=exc.code)) from exc
        except RegistryError as exc:
            raise _registry_unavailable() from exc

        return {"status": "approved", "target": _target_summary(target)}

    @app.post("/company/targets/{target_id}/revoke")
    async def revoke_company_target_endpoint(request: Request, target_id: str):
        # Operator scope only: the central middleware denies browser sessions.
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))
        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))
        try:
            target = runtime.revoke_company_target(target_id)
        except CompanyTargetOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=_safe_json_error(
                exc.code, status_code=exc.status_code, error_code=exc.code)) from exc
        except RegistryError as exc:
            raise _registry_unavailable() from exc
        return {"status": "revoked", "target": _target_summary(target)}

    @app.post("/company/targets/{target_id}/connect")
    async def connect_company_target_endpoint(request: Request, target_id: str):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        body = await _read_bounded_json(
            request, runtime.max_payload_bytes, "invalid_company_connection_request")

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_connection_request", status_code=400, error_code="invalid_company_connection_request"))

        try:
            payload = CompanyConnectionRequest.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_connection_request", status_code=400, error_code="invalid_company_connection_request"))

        if not runtime.login_fits(target_id, payload.password.get_secret_value()):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_connection_request", status_code=400, error_code="invalid_company_connection_request"))

        if payload.target_id and payload.target_id != target_id:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_connection_request", status_code=400, error_code="invalid_company_connection_request"))

        target = runtime.company_targets.get(target_id)
        if target is None:
            raise HTTPException(status_code=404, detail=_safe_json_error(
                "unknown_company_target", status_code=404, error_code="unknown_company_target"))
        if not runtime.is_company_target_approved(target_id):
            raise HTTPException(status_code=409, detail=_safe_json_error(
                "company_target_not_approved", status_code=409, error_code="company_target_not_approved"))

        if payload.database is not None:
            try:
                runtime.validate_company_database_scope(
                    target_id, payload.database, session_token=session_token,
                    login_binding=runtime.company_login_binding(payload.username))
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=_safe_json_error(
                    str(exc), status_code=409, error_code=str(exc))) from exc

        connection = None
        try:
            destination = runtime.resolve_and_validate_approved_company_target(
                target_id)
            # Per-request login: used for this connection only, never stored.
            connection = runtime.connect_company_target_mysql(
                destination,
                username=payload.username,
                password=payload.password.get_secret_value(),
                database=payload.database,
                connect_timeout=3,
                tls_hostname=target.tls_hostname or target.host,
                tls_ca_path=runtime.company_tls_ca_path,
            )
            return {"status": "connected"}
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "database_connection_failed", status_code=500, error_code="database_connection_failed")) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "database_connection_failed", status_code=500, error_code="database_connection_failed")) from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

    @app.post("/company/targets/{target_id}/validate")
    async def validate_company_target_sql_endpoint(request: Request, target_id: str):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        body = await _read_bounded_json(
            request, _payload_limit_for(runtime, "POST", request.url.path),
            "invalid_company_validation_request")

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_validation_request", status_code=400, error_code="invalid_company_validation_request"))

        try:
            payload = CompanyValidationRequest.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_validation_request", status_code=400, error_code="invalid_company_validation_request"))
        if not runtime.login_fits(target_id, payload.password.get_secret_value()):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_validation_request", status_code=400, error_code="invalid_company_validation_request"))

        target = runtime.company_targets.get(target_id)
        if target is None:
            raise HTTPException(status_code=404, detail=_safe_json_error(
                "unknown_company_target", status_code=404, error_code="unknown_company_target"))
        if not runtime.is_company_target_approved(target_id):
            raise HTTPException(status_code=409, detail=_safe_json_error(
                "company_target_not_approved", status_code=409, error_code="company_target_not_approved"))

        if payload.database is not None:
            if not validate_database_identifier(payload.database):
                raise HTTPException(status_code=400, detail=_safe_json_error(
                    "invalid_database", status_code=400, error_code="invalid_database"))
            try:
                runtime.validate_company_database_scope(
                    target_id, payload.database, session_token=session_token,
                    login_binding=runtime.company_login_binding(payload.username))
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=_safe_json_error(
                    str(exc), status_code=409, error_code=str(exc))) from exc

        # Refusals need only the submitted text, so they are decided before any
        # connection to the target is opened. Same error codes as before.
        sql_text = payload.sql.strip()
        if not sql_text:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_sql", status_code=400, error_code="invalid_sql"))
        from backend.validation_results import (
            batch_result, build_statement_result, early_script_error, script_error)
        try:
            error = early_script_error(sql_text)
            if error is None:
                all_facts = parse_sql(sql_text)
                error = script_error(sql_text, all_facts)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "database_validation_failed", status_code=500, error_code="database_validation_failed")) from exc
        # Comment-only SQL, executable comments, DELIMITER scripts, stored programs
        # mixed with other statements, and more than 16 statements are refused as a
        # whole (400).
        if error is not None:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                error, status_code=400, error_code=error))

        connection = None
        try:
            destination = runtime.resolve_and_validate_approved_company_target(
                target_id)
            # Per-request login: used for this connection only, never stored.
            connection = runtime.connect_company_target_mysql(
                destination,
                username=payload.username,
                password=payload.password.get_secret_value(),
                database=payload.database,
                connect_timeout=3,
                tls_hostname=target.tls_hostname or target.host,
                tls_ca_path=runtime.company_tls_ca_path,
            )
            connection = runtime.require_read_only_session(connection)

            from backend.evidence_state import CONNECTED, connection_failed
            analyses = analyze_batch(all_facts)
            reports = [score_statement(analysis, batch_size=len(
                analyses)) for analysis in analyses]
            statements = []

            statement_connection_state = CONNECTED
            for report, analysis in zip(reports, analyses):
                if connection is None:
                    # The read-only session was lost on an earlier statement and the
                    # connection closed: static analysis only from here on.
                    statements.append(build_statement_result(
                        report, analysis, DatabaseEvidence(available=False, error="collection_failed"),
                        None, statement_connection_state))
                    continue
                # Evidence collection on the already-validated connection. A collector
                # failure degrades to "evidence unavailable" (same as local); it never
                # turns a usable static result into a 500.
                try:
                    if select_not_eligible_for_plan(report.facts):
                        # Same SELECT eligibility rule as local (the collector applies
                        # it too): a lossy parse or an unreviewed function call gets no
                        # plan request.
                        evidence = DatabaseEvidence(available=False, error=PLAN_NOT_ELIGIBLE)
                    else:
                        evidence = collect_statement_evidence(
                            report.facts.raw_sql, connection=connection, source_facts=report.facts)
                except ReadOnlySessionLost:
                    # The collector closed the connection; nothing more is sent on it.
                    connection = None
                    statements.append(build_statement_result(
                        report, analysis, DatabaseEvidence(available=False, error="collection_failed"),
                        None, CONNECTED))
                    statement_connection_state = connection_failed("collection_failed")
                    continue
                except Exception:
                    evidence = DatabaseEvidence(available=False, error="collection_failed")
                if payload.database is None:
                    # Never let collect_metadata fall back to the local .env database:
                    # remote metadata only ever uses the discovered, bound database.
                    # Without one, metadata is not requested.
                    metadata = None
                else:
                    try:
                        metadata = collect_metadata(
                            report.facts.tables, connection=connection, database=payload.database)
                    except Exception:
                        metadata = MetadataEvidence(status="unavailable")

                # Same scoring pipeline, payload and evidence states as local
                # /api/validate; the connection is live, so it is "connected".
                statements.append(build_statement_result(report, analysis, evidence, metadata, CONNECTED))

            # Same response shape as local: analysis_mode and evidence_summary are
            # derived from the statements' evidence states.
            return batch_result(statements, CONNECTED)
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                str(exc), status_code=400, error_code=str(exc))) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "database_validation_failed", status_code=500, error_code="database_validation_failed")) from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

    async def _company_diagnostic(request: Request, target_id: str, name: str, prepare,
                                  model=CompanyDiagnosticRequest, limit: int | None = None):
        """Run one optional diagnostic collector for an approved company target.

        Same gates as /validate (origin, session, approved target, database scope,
        DNS and IP identity, TLS, read-only session). prepare(payload) makes any refusal
        that needs no connection and returns the collector, which sends only its own
        fixed queries. Only the consequence map carries SQL, and it is never sent on.
        """
        session_token = _request_session(request)
        body = await _read_bounded_json(
            request, limit or runtime.max_payload_bytes, f"invalid_{name}_request")
        try:
            payload = model.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                f"invalid_{name}_request", status_code=400, error_code=f"invalid_{name}_request"))
        if not runtime.login_fits(target_id, payload.password.get_secret_value()):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                f"invalid_{name}_request", status_code=400, error_code=f"invalid_{name}_request"))

        target = runtime.company_targets.get(target_id)
        if target is None:
            raise HTTPException(status_code=404, detail=_safe_json_error(
                "unknown_company_target", status_code=404, error_code="unknown_company_target"))
        if not runtime.is_company_target_approved(target_id):
            raise HTTPException(status_code=409, detail=_safe_json_error(
                "company_target_not_approved", status_code=409, error_code="company_target_not_approved"))
        if not validate_database_identifier(payload.database):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_database", status_code=400, error_code="invalid_database"))
        try:
            runtime.validate_company_database_scope(
                target_id, payload.database, session_token=session_token,
                login_binding=runtime.company_login_binding(payload.username))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=_safe_json_error(
                str(exc), status_code=409, error_code=str(exc))) from exc

        collect = prepare(payload)
        connection = None
        try:
            destination = runtime.resolve_and_validate_approved_company_target(target_id)
            # Per-request login: used for this connection only, never stored.
            connection = runtime.connect_company_target_mysql(
                destination,
                username=payload.username,
                password=payload.password.get_secret_value(),
                database=payload.database,
                connect_timeout=3,
                tls_hostname=target.tls_hostname or target.host,
                tls_ca_path=runtime.company_tls_ca_path,
            )
            connection = runtime.require_read_only_session(connection)
            return collect(connection)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                str(exc), status_code=400, error_code=str(exc))) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=_safe_json_error(
                f"{name}_failed", status_code=500, error_code=f"{name}_failed")) from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

    @app.post("/company/targets/{target_id}/observed-performance")
    async def company_observed_performance_endpoint(request: Request, target_id: str):
        """Historical schema workload for an approved company target (optional diagnostic)."""
        from backend import observed_performance
        return await _company_diagnostic(
            request, target_id, "observed_performance",
            lambda payload: lambda conn: observed_performance.collect_observed_performance(conn, payload.database))

    @app.post("/company/targets/{target_id}/lock-waits")
    async def company_lock_waits_endpoint(request: Request, target_id: str):
        """A snapshot of InnoDB lock waits for an approved company target (optional diagnostic)."""
        from backend import lock_diagnostics
        return await _company_diagnostic(
            request, target_id, "lock_waits",
            lambda payload: lambda conn: lock_diagnostics.collect_lock_waits(conn, payload.database))

    @app.post("/company/targets/{target_id}/consequence-map")
    async def company_consequence_map_endpoint(request: Request, target_id: str):
        """The Change Consequence Map for an approved company target."""
        from backend.consequences import map_statement
        from backend.validation_results import early_script_error, script_error

        def refuse(code: str):
            raise HTTPException(status_code=400, detail=_safe_json_error(code, status_code=400, error_code=code))

        def prepare(payload):
            sql_text = payload.sql.strip()
            if not sql_text:
                refuse("invalid_sql")
            try:
                error = early_script_error(sql_text)
                if error is None:
                    all_facts = parse_sql(sql_text)
                    error = script_error(sql_text, all_facts)
                    if error is None and payload.statement > len(all_facts):
                        error = "statement_not_found"
            except Exception:
                refuse("consequence_map_failed")
            if error is not None:
                refuse(error)

            def collect(conn):
                result = map_statement(all_facts, payload.statement - 1, conn, payload.database,
                                       workload=payload.include_workload)
                result["connection"] = "connected"
                return result
            return collect

        return await _company_diagnostic(
            request, target_id, "consequence_map", prepare, model=CompanyConsequenceRequest,
            limit=_payload_limit_for(runtime, "POST", request.url.path))

    @app.post("/company/targets/{target_id}/databases")
    async def discover_company_databases_endpoint(request: Request, target_id: str):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        # Fixed-purpose discovery: the body carries only the per-request MySQL login.
        # No query, host, port, or other destination input is accepted.
        body = await _read_bounded_json(
            request, runtime.max_payload_bytes, "invalid_database_discovery_request")
        try:
            payload = CompanyDiscoveryRequest.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_database_discovery_request", status_code=400, error_code="invalid_database_discovery_request"))

        if not runtime.login_fits(target_id, payload.password.get_secret_value()):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_database_discovery_request", status_code=400, error_code="invalid_database_discovery_request"))

        try:
            return runtime.discover_company_databases(
                target_id,
                username=payload.username,
                password=payload.password.get_secret_value(),
                session_token=session_token,
            )
        except CompanyTargetOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=_safe_json_error(
                exc.code, status_code=exc.status_code, error_code=exc.code)) from exc
        except Exception as exc:
            # Same safe connection codes as /validate; anything else stays generic.
            code = str(exc) if isinstance(exc, ValueError) else ""
            if code not in COMPANY_CONNECTION_ERROR_CODES:
                code = "database_discovery_failed"
            raise HTTPException(status_code=500, detail=_safe_json_error(
                code, status_code=500, error_code=code)) from exc

    def _request_session(request: Request) -> str:
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))
        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace("Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))
        return session_token

    @app.post("/company/target-requests")
    async def create_target_request_endpoint(request: Request):
        # Asks for a target. Nothing is approved and no connection is made: the
        # console shows the exact request and the code needed to approve it.
        session_token = _request_session(request)
        body = await _read_bounded_json(
            request, _payload_limit_for(runtime, "POST", request.url.path), "invalid_target_request")
        try:
            payload = TargetRequestBody.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_target_request", status_code=400, error_code="invalid_target_request"))
        try:
            pending = runtime.create_target_request(session_token, payload)
        except CompanyTargetOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=_safe_json_error(
                exc.code, status_code=exc.status_code, error_code=exc.code)) from exc
        logger.info("target request awaiting console approval")
        return {
            "status": "awaiting_approval",
            "request_id": pending.request_id,
            "expires_in_seconds": TARGET_REQUEST_TTL_SECONDS,
        }

    @app.post("/company/target-requests/confirm")
    async def confirm_target_request_endpoint(request: Request):
        session_token = _request_session(request)
        body = await _read_bounded_json(request, runtime.max_payload_bytes, "invalid_target_confirmation")
        try:
            payload = TargetRequestConfirmBody.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_target_confirmation", status_code=400, error_code="invalid_target_confirmation"))
        try:
            target = runtime.confirm_target_request(session_token, payload.request_id, payload.approval_code)
        except CompanyTargetOperationError as exc:
            logger.info("target request confirmation refused")
            raise HTTPException(status_code=exc.status_code, detail=_safe_json_error(
                exc.code, status_code=exc.status_code, error_code=exc.code)) from exc
        except RegistryError as exc:
            raise _registry_unavailable() from exc
        logger.info("target approved from the console code")
        return {"status": "approved", "target": _target_summary(target)}

    @app.post("/company/targets/{target_id}/explain")
    async def execute_company_explain_endpoint(request: Request, target_id: str):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))
        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))
        body = await _read_bounded_json(
            request, runtime.max_payload_bytes, "invalid_company_explain_request")
        try:
            payload = CompanyExplainRequest.model_validate(body)
        except (TypeError, ValueError, ValidationError):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_company_explain_request", status_code=400, error_code="invalid_company_explain_request"))
        if payload.operation not in D2_EXPLAIN_OPERATIONS:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "unsupported_evidence_operation", status_code=400, error_code="unsupported_evidence_operation"))
        try:
            result = runtime.execute_company_explain(
                target_id, payload.operation, payload.database, payload.table,
                username=payload.username,
                password=payload.password.get_secret_value(),
                session_token=session_token)
        except ValueError as exc:
            code = str(exc)
            if code in {"company_target_not_approved", "invalid_database", "invalid_table", "invalid_explain_statement", "unsupported_evidence_operation", "plan_not_collected_read_only"}:
                raise HTTPException(status_code=400, detail=_safe_json_error(
                    code, status_code=400, error_code=code)) from exc
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "explain_execution_failed", status_code=500, error_code="explain_execution_failed")) from exc
        return {"status": "authorized", "target_id": target_id, "operation": payload.operation, "database": payload.database, "table": payload.table, "explain": result}

    @app.delete("/company/targets/{target_id}")
    async def delete_company_target(request: Request, target_id: str):
        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        try:
            runtime.delete_company_target(target_id)
        except CompanyTargetOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=_safe_json_error(
                exc.code, status_code=exc.status_code, error_code=exc.code)) from exc
        except RegistryError as exc:
            raise _registry_unavailable() from exc
        return {"status": "deleted", "target_id": target_id}

    @app.post("/db/test")
    async def db_test(request: Request):
        if not runtime.allows_database:
            raise HTTPException(status_code=404, detail=_safe_json_error(
                "not_found", status_code=404, error_code="not_found"))

        origin = request.headers.get("Origin")
        if not runtime.validate_origin(origin):
            raise HTTPException(status_code=401, detail=_safe_json_error(
                "invalid_origin", status_code=401, error_code="invalid_origin"))

        bearer = request.headers.get("Authorization", "")
        session_token = bearer.replace(
            "Bearer ", "", 1).strip() if bearer else ""
        valid, reason = runtime.validate_session(session_token, origin)
        if not valid:
            raise HTTPException(status_code=401, detail=_safe_json_error(
                reason or "invalid_session", status_code=401, error_code=reason or "invalid_session"))

        content_type = request.headers.get("content-type", "")
        if "application/json" not in content_type.lower():
            raise HTTPException(status_code=415, detail=_safe_json_error(
                "unsupported_media_type", status_code=415, error_code="unsupported_media_type"))

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_db_request", status_code=400, error_code="invalid_db_request"))

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_db_request", status_code=400, error_code="invalid_db_request"))

        if len(str(body)) > runtime.max_payload_bytes:
            raise HTTPException(status_code=413, detail=_safe_json_error(
                "request_too_large", status_code=413, error_code="request_too_large"))

        try:
            payload = DatabaseConnectionRequest.model_validate(body)
        except ValidationError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "invalid_db_request", status_code=400, error_code="invalid_db_request"))

        try:
            target_host, target_port = validate_database_target(
                payload.host, payload.port)
        except ValueError:
            raise HTTPException(status_code=400, detail=_safe_json_error(
                "database_target_not_allowed", status_code=400, error_code="database_target_not_allowed"))

        connection = None
        try:
            connection = pymysql.connect(
                host=target_host,
                port=target_port,
                user=payload.username,
                password=payload.password,
                database=payload.database,
                connect_timeout=3,
                read_timeout=3,
                write_timeout=3,
                autocommit=True,
                charset="utf8mb4",
            )
            return {"status": "connected"}
        except (pymysql.MySQLError, TimeoutError, OSError):
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "database_connection_failed", status_code=500, error_code="database_connection_failed"))
        except Exception:
            raise HTTPException(status_code=500, detail=_safe_json_error(
                "database_connection_failed", status_code=500, error_code="database_connection_failed"))
        finally:
            if connection is not None:
                connection.close()

    return app


def create_stage2_app(*, bind_host: str = DEFAULT_BIND_HOST, port: int = DEFAULT_PORT,
                      allowed_origins: list[str] | None = None) -> FastAPI:
    if bind_host != DEFAULT_BIND_HOST:
        raise ValueError(
            "Stage 2 connector bind host must be exactly 127.0.0.1")
    runtime = ConnectorRuntime(
        bind_host=bind_host,
        port=port,
        allowed_origins=list(allowed_origins or DEFAULT_ALLOWED_ORIGINS),
        pairing_ttl_seconds=300,
        session_ttl_seconds=900,
        allows_database=True,
        database_capabilities=["mysql_connection_test"],
    )
    return create_app(runtime=runtime)
