"""Read-only dependency and workload inspection for the consequence map.

Fixed, application-owned queries with bound values, on a connection the caller opened
and confirmed read-only. Submitted SQL is never sent; only the table and column names
read from it are bound as values. Trigger, routine, event and view definitions are
searched inside MySQL and never returned. Grant text is read only to decide what an
empty result can mean, and never leaves this module. Nothing is logged or kept.

The rule behind every check: information_schema leaves out rows the login may not see,
without an error. A returned row establishes a relationship. An empty result means
"not found" only when the login's own grants show it would have seen one; otherwise it
is "incomplete".
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .change_operations import Change, TableName
from .db import mysql_errno, read_only_value_confirmed
from .lock_diagnostics import collect_lock_waits
from .observed_performance import collect_observed_performance

# Check states. "possible" is a relationship state, not a check state.
CONFIRMED = "confirmed"
NOT_FOUND = "not_found"
INCOMPLETE = "incomplete"
NOT_INSPECTED = "not_inspected"
UNSUPPORTED = "unsupported"
PERMISSION_DENIED = "permission_denied"

MAX_TARGETS = 5
MAX_TABLES = 20
MAX_ROWS = 50
MAX_DEPTH = 3
DEADLINE_SECONDS = 10.0

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_PRIVILEGE_ERRNOS = frozenset({1044, 1142, 1143, 1227})
# Connection lost, server gone, or a driver-level failure: nothing more is sent.
_LOST_ERRNOS = frozenset({2006, 2013, 0})

_HINT = "/*+ MAX_EXECUTION_TIME(2000) */"
_LIMIT = MAX_ROWS + 1

VERSION_SQL = ("SELECT VERSION() AS version, @@version_comment AS version_comment, "
               "@@SESSION.transaction_read_only AS transaction_read_only")
SETTINGS_SQL = ("SELECT @@GLOBAL.lower_case_table_names AS lower_case_table_names, "
                "@@GLOBAL.performance_schema AS performance_schema")
GRANTS_SQL = "SHOW GRANTS"
TABLE_SQL = (f"SELECT {_HINT} TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, ENGINE, ROW_FORMAT, CREATE_OPTIONS, "
             "TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, TABLE_COLLATION FROM information_schema.TABLES "
             "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s LIMIT 2")
COLUMNS_SQL = (f"SELECT {_HINT} COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, EXTRA, CHARACTER_SET_NAME, COLLATION_NAME, "
               "GENERATION_EXPRESSION FROM information_schema.COLUMNS "
               "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION LIMIT 1018")
INDEXES_SQL = (f"SELECT {_HINT} INDEX_NAME, COLUMN_NAME, SEQ_IN_INDEX, NON_UNIQUE, INDEX_TYPE "
               "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
               "ORDER BY INDEX_NAME, SEQ_IN_INDEX LIMIT 500")
_FK_SELECT = (
    f"SELECT {_HINT} k.CONSTRAINT_SCHEMA, k.CONSTRAINT_NAME, k.TABLE_SCHEMA, k.TABLE_NAME, k.COLUMN_NAME, "
    "k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, "
    "r.DELETE_RULE, r.UPDATE_RULE "
    "FROM information_schema.KEY_COLUMN_USAGE k "
    "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
    "ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
    "AND r.TABLE_NAME = k.TABLE_NAME "
)
_FK_ORDER = f" ORDER BY k.TABLE_SCHEMA, k.TABLE_NAME, k.CONSTRAINT_NAME, k.ORDINAL_POSITION LIMIT {_LIMIT}"
FK_CHILDREN_SQL = _FK_SELECT + "WHERE k.REFERENCED_TABLE_SCHEMA = %s AND k.REFERENCED_TABLE_NAME = %s" + _FK_ORDER
FK_PARENTS_SQL = (_FK_SELECT + "WHERE k.TABLE_SCHEMA = %s AND k.TABLE_NAME = %s "
                  "AND k.REFERENCED_TABLE_NAME IS NOT NULL" + _FK_ORDER)
VIEWS_SQL = (f"SELECT {_HINT} VIEW_SCHEMA, VIEW_NAME FROM information_schema.VIEW_TABLE_USAGE "
             "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
             f"ORDER BY VIEW_SCHEMA, VIEW_NAME LIMIT {_LIMIT}")
# The definition is searched in MySQL; only the two flags come back.
VIEW_TEXT_SQL = (f"SELECT {_HINT} (VIEW_DEFINITION IS NULL OR VIEW_DEFINITION = '') AS hidden, "
                 "LOCATE(%s, LOWER(VIEW_DEFINITION)) > 0 AS mentions "
                 "FROM information_schema.VIEWS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s LIMIT 2")
TRIGGERS_SQL = (f"SELECT {_HINT} TRIGGER_SCHEMA, TRIGGER_NAME, EVENT_MANIPULATION, ACTION_TIMING, "
                "REGEXP_LIKE(ACTION_STATEMENT, %s, 'i') AS mentions "
                "FROM information_schema.TRIGGERS "
                "WHERE EVENT_OBJECT_SCHEMA = %s AND EVENT_OBJECT_TABLE = %s "
                f"ORDER BY TRIGGER_NAME LIMIT {_LIMIT}")
OTHER_TRIGGERS_SQL = (f"SELECT {_HINT} TRIGGER_SCHEMA, TRIGGER_NAME, EVENT_OBJECT_TABLE "
                      "FROM information_schema.TRIGGERS "
                      "WHERE TRIGGER_SCHEMA = %s AND EVENT_OBJECT_TABLE <> %s "
                      f"AND REGEXP_LIKE(ACTION_STATEMENT, %s, 'i') ORDER BY TRIGGER_NAME LIMIT {_LIMIT}")
ROUTINES_SQL = (f"SELECT {_HINT} ROUTINE_SCHEMA, ROUTINE_NAME, ROUTINE_TYPE FROM information_schema.ROUTINES "
                "WHERE ROUTINE_SCHEMA = %s AND REGEXP_LIKE(ROUTINE_DEFINITION, %s, 'i') "
                f"ORDER BY ROUTINE_NAME LIMIT {_LIMIT}")
ROUTINE_COUNT_SQL = (f"SELECT {_HINT} COUNT(*) AS total, COUNT(ROUTINE_DEFINITION) AS readable "
                     "FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA = %s")
EVENTS_SQL = (f"SELECT {_HINT} EVENT_SCHEMA, EVENT_NAME FROM information_schema.EVENTS "
              "WHERE EVENT_SCHEMA = %s AND REGEXP_LIKE(EVENT_DEFINITION, %s, 'i') "
              f"ORDER BY EVENT_NAME LIMIT {_LIMIT}")
CHECKS_SQL = (f"SELECT {_HINT} c.CONSTRAINT_NAME, REGEXP_LIKE(c.CHECK_CLAUSE, %s, 'i') AS mentions "
              "FROM information_schema.TABLE_CONSTRAINTS t "
              "JOIN information_schema.CHECK_CONSTRAINTS c "
              "ON c.CONSTRAINT_SCHEMA = t.CONSTRAINT_SCHEMA AND c.CONSTRAINT_NAME = t.CONSTRAINT_NAME "
              "WHERE t.TABLE_SCHEMA = %s AND t.TABLE_NAME = %s AND t.CONSTRAINT_TYPE = 'CHECK' "
              f"ORDER BY c.CONSTRAINT_NAME LIMIT {_LIMIT}")

# Workload, only when the operator asks for it.
MDL_INSTRUMENT_SQL = ("SELECT ENABLED FROM performance_schema.setup_instruments "
                      "WHERE NAME = 'wait/lock/metadata/sql/mdl'")
MDL_SQL = (f"SELECT {_HINT} m.LOCK_TYPE, m.LOCK_DURATION, m.LOCK_STATUS, t.PROCESSLIST_ID, t.PROCESSLIST_TIME "
           "FROM performance_schema.metadata_locks m "
           "LEFT JOIN performance_schema.threads t ON t.THREAD_ID = m.OWNER_THREAD_ID "
           "WHERE m.OBJECT_TYPE = 'TABLE' AND m.OBJECT_SCHEMA = %s AND m.OBJECT_NAME = %s "
           "AND (t.PROCESSLIST_ID IS NULL OR t.PROCESSLIST_ID <> CONNECTION_ID()) "
           f"ORDER BY t.PROCESSLIST_ID LIMIT {_LIMIT}")
INDEX_IO_SQL = (f"SELECT {_HINT} INDEX_NAME, COUNT_READ, COUNT_WRITE "
                "FROM performance_schema.table_io_waits_summary_by_index_usage "
                "WHERE OBJECT_SCHEMA = %s AND OBJECT_NAME = %s ORDER BY INDEX_NAME LIMIT 70")
UPTIME_SQL = "SHOW GLOBAL STATUS LIKE 'Uptime'"

FIXED_SQL = (
    VERSION_SQL, SETTINGS_SQL, GRANTS_SQL, TABLE_SQL, COLUMNS_SQL, INDEXES_SQL, FK_CHILDREN_SQL,
    FK_PARENTS_SQL, VIEWS_SQL, VIEW_TEXT_SQL, TRIGGERS_SQL, OTHER_TRIGGERS_SQL, ROUTINES_SQL,
    ROUTINE_COUNT_SQL, EVENTS_SQL, CHECKS_SQL, MDL_INSTRUMENT_SQL, MDL_SQL, INDEX_IO_SQL, UPTIME_SQL,
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _Stop(Exception):
    """Nothing more may be sent: deadline passed or the connection is unusable."""


@dataclass
class Check:
    area: str
    status: str
    detail: str
    table: str | None = None


@dataclass
class Grants:
    """What the login's own grants prove. Privileges through roles are counted only
    when SHOW GRANTS lists them as ordinary grant lines."""

    understood: bool = False
    has_revoke: bool = False
    global_privileges: frozenset[str] = frozenset()
    schema_privileges: dict[str, set[str]] = field(default_factory=dict)
    table_privileges: dict[tuple[str, str], set[str]] = field(default_factory=dict)

    def _proves(self, privileges: set[str] | frozenset[str], wanted: set[str]) -> bool:
        return bool(privileges & (wanted | {"ALL PRIVILEGES"}))

    def everywhere(self, wanted: set[str]) -> bool:
        return self.understood and not self.has_revoke and self._proves(self.global_privileges, wanted)

    def on_schema(self, schema: str, wanted: set[str]) -> bool:
        return self.understood and not self.has_revoke and (
            self._proves(self.global_privileges, wanted)
            or self._proves(self.schema_privileges.get(schema, set()), wanted))

    def on_table(self, schema: str, table: str, wanted: set[str]) -> bool:
        return self.on_schema(schema, wanted) or (
            self.understood and not self.has_revoke
            and self._proves(self.table_privileges.get((schema, table), set()), wanted))


_GRANT = re.compile(r"^GRANT (?P<privileges>.+?) ON (?:(?:TABLE|FUNCTION|PROCEDURE) )?"
                    r"(?P<schema>\*|`(?:[^`]|``)+`)\.(?P<object>\*|`(?:[^`]|``)+`) TO .+$")
_ROLE_GRANT = re.compile(r"^GRANT `(?:[^`]|``)*`@`(?:[^`]|``)*`(?:, ?`(?:[^`]|``)*`@`(?:[^`]|``)*`)* TO .+$")


def parse_grants(lines: list[str]) -> Grants:
    grants = Grants(understood=bool(lines))
    global_privileges: set[str] = set()
    for line in lines:
        if line.startswith("REVOKE "):
            grants.has_revoke = True
            continue
        if line.startswith("GRANT PROXY ON ") or _ROLE_GRANT.match(line):
            continue
        match = _GRANT.match(line)
        if match is None:
            grants.understood = False
            continue
        if line.startswith(("GRANT EXECUTE ON FUNCTION ", "GRANT EXECUTE ON PROCEDURE ")):
            continue
        # Column-level privileges ("SELECT (`a`)") do not prove sight of a whole table.
        # The comma between names is required: optional, a run of backticks in the server's
        # text could be split in exponentially many ways and hang the process.
        text = re.sub(r"[A-Z ]+ \(`(?:[^`]|``)*`(?:, `(?:[^`]|``)*`)*\)", "", match["privileges"])
        privileges = {part.strip() for part in text.split(",") if part.strip()}
        schema, name = match["schema"], match["object"]
        if schema == "*":
            global_privileges |= privileges
            continue
        schema = schema[1:-1].replace("``", "`")
        if name == "*":
            # A pattern grant: only an exact name (escapes removed) is relied on.
            if re.search(r"(?<!\\)%", schema):
                continue
            schema = schema.replace("\\_", "_").replace("\\%", "%")
            grants.schema_privileges.setdefault(schema, set()).update(privileges)
        else:
            grants.table_privileges.setdefault((schema, name[1:-1].replace("``", "`")), set()).update(privileges)
    grants.global_privileges = frozenset(global_privileges)
    return grants


@dataclass
class Server:
    version: str | None = None
    flavor: str = "unknown"  # "mysql", "mariadb" or "unknown"
    series: str | None = None  # "8.0" or "8.4" when supported
    patch: int | None = None
    lower_case_table_names: int | None = None
    performance_schema: bool | None = None


def parse_version(version: str, comment: str = "") -> Server:
    server = Server(version=version)
    if "mariadb" in (version + " " + comment).lower():
        server.flavor = "mariadb"
        return server
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
    if not match:
        return server
    server.flavor = "mysql"
    major, minor, patch = (int(part) for part in match.groups())
    if (major, minor) in ((8, 0), (8, 4)):
        server.series, server.patch = f"{major}.{minor}", patch
    return server


@dataclass
class Table:
    schema: str
    name: str
    status: str = NOT_INSPECTED
    info: dict = field(default_factory=dict)
    columns: list[dict] = field(default_factory=list)
    indexes: dict[str, dict] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass
class Inspection:
    database: str
    collected_at: str
    server: Server = field(default_factory=Server)
    tables: dict[str, Table] = field(default_factory=dict)
    # Keys of the statement's own target tables, by the name the statement used.
    targets: dict[TableName, str] = field(default_factory=dict)
    foreign_keys: list[dict] = field(default_factory=list)
    views: list[dict] = field(default_factory=list)
    triggers: list[dict] = field(default_factory=list)
    text_matches: list[dict] = field(default_factory=list)
    check_constraints: list[dict] = field(default_factory=list)
    metadata_locks: list[dict] = field(default_factory=list)
    index_io: list[dict] = field(default_factory=list)
    uptime_seconds: int | None = None
    lock_waits: list[dict] = field(default_factory=list)
    digest_families: list[dict] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)


class _Collector:
    def __init__(self, cursor: Any, inspection: Inspection):
        self.cursor = cursor
        self.out = inspection
        self.grants = Grants()
        self.deadline = time.monotonic() + DEADLINE_SECONDS

    def check(self, area: str, status: str, detail: str, table: str | None = None) -> None:
        self.out.checks.append(Check(area, status, detail, table))

    def send(self, sql: str, params: tuple = (), cap: int = 1100) -> list[dict]:
        if time.monotonic() >= self.deadline:
            raise _Stop
        self.cursor.execute(sql, params or None)
        rows = list(self.cursor.fetchmany(cap))
        if not all(isinstance(row, dict) for row in rows):
            raise ValueError("unexpected_response")
        return rows

    def query(self, area: str, table: str | None, sql: str, params: tuple) -> list[dict] | None:
        """Rows, or None after recording why this source could not be read."""
        try:
            rows = self.send(sql, params)
        except _Stop:
            raise
        except Exception as exc:
            errno = mysql_errno(exc)
            if errno in _LOST_ERRNOS or errno is None and not isinstance(exc, ValueError):
                raise _Stop from None
            if errno in _PRIVILEGE_ERRNOS:
                self.check(area, PERMISSION_DENIED, "The login may not read this source.", table)
            else:
                self.check(area, INCOMPLETE, "This source could not be read.", table)
            return None
        return rows

    def bounded(self, area: str, table: str | None, rows: list[dict]) -> tuple[list[dict], bool]:
        if len(rows) > MAX_ROWS:
            self.check(area, INCOMPLETE, f"More than {MAX_ROWS} rows; only the first {MAX_ROWS} are shown.", table)
            return rows[:MAX_ROWS], True
        return rows, False

    def outcome(self, area: str, table: str, found: int, proven: bool, what: str, needs: str) -> None:
        if found:
            status = CONFIRMED if proven else INCOMPLETE
            detail = (f"{found} {what} found." if proven else
                      f"{found} {what} found. There may be others this login cannot see ({needs}).")
        elif proven:
            status, detail = NOT_FOUND, f"No {what} found; the login's grants allow it to see them."
        else:
            status = INCOMPLETE
            detail = f"No {what} visible to this login. This does not show that none exist ({needs})."
        self.check(area, status, detail, table)

    # -- server ---------------------------------------------------------------

    def server(self) -> bool:
        rows = self.send(VERSION_SQL)
        if len(rows) != 1 or not read_only_value_confirmed(rows[0]):
            # Fail closed: nothing more is sent on a session not confirmed read-only.
            self.check("server", NOT_INSPECTED, "The session could not be confirmed read-only.")
            return False
        server = parse_version(str(rows[0].get("version")), str(rows[0].get("version_comment")))
        self.out.server = server
        if server.flavor != "mysql" or server.series is None:
            self.check("server", UNSUPPORTED,
                       "Database inspection supports MySQL 8.0 and 8.4 only; nothing else was read.")
            return False
        settings = self.query("server", None, SETTINGS_SQL, ())
        if settings:
            server.lower_case_table_names = settings[0].get("lower_case_table_names")
            server.performance_schema = settings[0].get("performance_schema") in (1, "1")
        self.check("server", CONFIRMED, f"MySQL {server.version}.")
        try:
            rows = self.send(GRANTS_SQL, cap=501)
            lines = [str(next(iter(row.values()))) for row in rows]
            self.grants = parse_grants(lines) if len(rows) <= 500 else Grants()
        except _Stop:
            raise
        except Exception:
            self.grants = Grants()
        if not self.grants.understood or self.grants.has_revoke:
            self.check("privileges", INCOMPLETE, "The login's grants could not be fully interpreted, so "
                       "empty results are reported as incomplete.")
        return True

    # -- tables ---------------------------------------------------------------

    def table(self, schema: str, name: str, *, detail: bool) -> Table | None:
        """Look up one table once. Returns None when the table budget is used up."""
        key = f"{schema}.{name}"
        table = self.out.tables.get(key)
        if table is not None and (not detail or table.columns or table.status != CONFIRMED):
            return table
        if table is None:
            if len(self.out.tables) >= MAX_TABLES:
                self.check("traversal", INCOMPLETE, f"Stopped at {MAX_TABLES} tables; "
                           "relationships beyond them were not followed.")
                return None
            rows = self.query("table", key, TABLE_SQL, (schema, name))
            if rows is None:
                table = self.out.tables[key] = Table(schema, name, INCOMPLETE)
                return table
            if len(rows) != 1:
                table = self.out.tables[key] = Table(schema, name, INCOMPLETE)
                self.outcome("table", key, 0, self.grants.on_table(schema, name, {"SELECT"}), "table of this name",
                             "needs a privilege on it")
                return table
            row = rows[0]
            # MySQL's own spelling of the names (lower_case_table_names).
            schema, name = str(row["TABLE_SCHEMA"]), str(row["TABLE_NAME"])
            key = f"{schema}.{name}"
            table = self.out.tables[key] = Table(schema, name, CONFIRMED, info=row)
        if detail:
            rows = self.query("columns", table.key, COLUMNS_SQL, (table.schema, table.name))
            table.columns = rows or []
            if rows is not None and not self.grants.on_table(table.schema, table.name, {"SELECT"}):
                self.check("columns", INCOMPLETE, "Columns without a privilege would not be listed.", table.key)
            rows = self.query("indexes", table.key, INDEXES_SQL, (table.schema, table.name))
            for row in rows or []:
                index = table.indexes.setdefault(str(row["INDEX_NAME"]), {
                    "columns": [], "unique": not row.get("NON_UNIQUE"), "type": row.get("INDEX_TYPE")})
                if row.get("COLUMN_NAME") is not None:
                    index["columns"].append(str(row["COLUMN_NAME"]))
        return table

    # -- relationships --------------------------------------------------------

    def foreign_keys(self, table: Table, *, direction: str, depth: int) -> list[dict]:
        area = "foreign_keys_referencing" if direction == "children" else "foreign_keys_declared"
        sql = FK_CHILDREN_SQL if direction == "children" else FK_PARENTS_SQL
        rows = self.query(area, table.key, sql, (table.schema, table.name))
        if rows is None:
            return []
        rows, _ = self.bounded(area, table.key, rows)
        grouped: dict[tuple, dict] = {}
        for row in rows:
            key = (row["TABLE_SCHEMA"], row["TABLE_NAME"], row["CONSTRAINT_NAME"])
            fk = grouped.setdefault(key, {
                "name": str(row["CONSTRAINT_NAME"]),
                "child": f"{row['TABLE_SCHEMA']}.{row['TABLE_NAME']}",
                "parent": f"{row['REFERENCED_TABLE_SCHEMA']}.{row['REFERENCED_TABLE_NAME']}",
                "columns": [], "parent_columns": [],
                "on_delete": str(row["DELETE_RULE"]), "on_update": str(row["UPDATE_RULE"]),
                "depth": depth,
            })
            fk["columns"].append(str(row["COLUMN_NAME"]))
            fk["parent_columns"].append(str(row["REFERENCED_COLUMN_NAME"]))
        found = list(grouped.values())
        for fk in found:
            if not any(known["child"] == fk["child"] and known["name"] == fk["name"] for known in self.out.foreign_keys):
                self.out.foreign_keys.append(fk)
        if direction == "children":
            # A referencing table may live in any schema.
            self.outcome(area, table.key, len(found), self.grants.everywhere({"SELECT"}),
                         "foreign keys referencing this table", "seeing all needs a global privilege such as SELECT")
        else:
            self.outcome(area, table.key, len(found), self.grants.on_table(table.schema, table.name, {"SELECT"}),
                         "foreign keys declared on this table", "needs a privilege on the table")
        return found

    def cascades(self, start: Table, operation: str, assigned: tuple[str, ...]) -> None:
        """Follow referential actions from a row change: only CASCADE and SET NULL move
        the change on to another table's rows."""
        frontier = [(start, operation, {column.lower() for column in assigned})]
        seen = {(start.key, operation, frozenset(column.lower() for column in assigned))}
        for depth in range(1, MAX_DEPTH + 1):
            following = []
            for table, event, columns in frontier:
                for fk in self.foreign_keys(table, direction="children", depth=depth):
                    referenced = {column.lower() for column in fk["parent_columns"]}
                    if event == "update" and not (referenced & columns):
                        continue
                    action = fk["on_delete"] if event == "delete" else fk["on_update"]
                    if action not in ("CASCADE", "SET NULL"):
                        continue
                    schema, _, name = fk["child"].partition(".")
                    child = self.table(schema, name, detail=False)
                    if child is None:
                        return
                    child_event = "delete" if event == "delete" and action == "CASCADE" else "update"
                    moved = frozenset(column.lower() for column in fk["columns"])
                    if (child.key, child_event, moved) not in seen:
                        seen.add((child.key, child_event, moved))
                        following.append((child, child_event, set(moved)))
            if not following:
                return
            frontier = following
        self.check("traversal", INCOMPLETE, f"Referential actions were followed {MAX_DEPTH} levels deep only.")

    def views(self, table: Table, columns: tuple[str, ...]) -> None:
        frontier, seen = [(table.schema, table.name)], set()
        for depth in range(1, MAX_DEPTH + 1):
            following = []
            for schema, name in frontier:
                key = f"{schema}.{name}"
                rows = self.query("views", key, VIEWS_SQL, (schema, name))
                if rows is None:
                    return
                rows, _ = self.bounded("views", key, rows)
                if depth == 1:
                    # Without SHOW VIEW, MySQL returns no usage rows at all, and no error.
                    proven = self.grants.everywhere({"SELECT"}) and self.grants.everywhere({"SHOW VIEW"})
                    self.outcome("views", key, len(rows), proven, "views that use this table",
                                 "seeing all needs global SELECT and SHOW VIEW privileges")
                for row in rows:
                    view = (str(row["VIEW_SCHEMA"]), str(row["VIEW_NAME"]))
                    if view in seen:
                        continue
                    seen.add(view)
                    entry = {"view": ".".join(view), "uses": key, "depth": depth, "column_mentions": {}}
                    self.out.views.append(entry)
                    if len(seen) > MAX_TABLES:
                        self.check("views", INCOMPLETE, f"Stopped after {MAX_TABLES} views.", table.key)
                        return
                    if depth == 1:
                        for column in columns[:5]:
                            entry["column_mentions"][column] = self.view_mentions(view, column)
                    following.append(view)
            if not following:
                return
            frontier = following
        self.check("views", INCOMPLETE, f"Views of views were followed {MAX_DEPTH} levels deep only.", table.key)

    def view_mentions(self, view: tuple[str, str], column: str) -> bool | None:
        rows = self.query("view_definitions", ".".join(view), VIEW_TEXT_SQL, (f"`{column.lower()}`", *view))
        if not rows or rows[0].get("hidden"):
            self.check("view_definitions", INCOMPLETE, "The view definition is not visible to this login "
                       "(SHOW VIEW), so its columns were not checked.", ".".join(view))
            return None
        return bool(rows[0].get("mentions"))

    def triggers(self, table: Table, columns: tuple[str, ...]) -> None:
        pattern = _word_pattern(columns) if columns else "(?!)"
        rows = self.query("triggers", table.key, TRIGGERS_SQL, (pattern, table.schema, table.name))
        if rows is None:
            return
        rows, _ = self.bounded("triggers", table.key, rows)
        for row in rows:
            self.out.triggers.append({
                "name": f"{row['TRIGGER_SCHEMA']}.{row['TRIGGER_NAME']}", "table": table.key,
                "event": str(row["EVENT_MANIPULATION"]), "timing": str(row["ACTION_TIMING"]),
                "mentions_column": bool(row.get("mentions")) if columns else False,
            })
        self.outcome("triggers", table.key, len(rows), self.grants.on_table(table.schema, table.name, {"TRIGGER"}),
                     "triggers on this table", "needs the TRIGGER privilege on the table")

    def text_search(self, table: Table) -> None:
        """Stored code that names the table. A name match shows neither that the code
        uses the table nor, when absent, that it does not (dynamic SQL)."""
        pattern = _word_pattern((table.name,))
        for area, kind, sql, params in (
            ("other_triggers", "trigger", OTHER_TRIGGERS_SQL, (table.schema, table.name, pattern)),
            ("routines", "routine", ROUTINES_SQL, (table.schema, pattern)),
            ("events", "event", EVENTS_SQL, (table.schema, pattern)),
        ):
            rows = self.query(area, table.key, sql, params)
            if rows is None:
                continue
            rows, _ = self.bounded(area, table.key, rows)
            for row in rows:
                name = row.get("TRIGGER_NAME") or row.get("ROUTINE_NAME") or row.get("EVENT_NAME")
                self.out.text_matches.append({
                    "kind": str(row.get("ROUTINE_TYPE") or kind).lower(),
                    "name": f"{table.schema}.{name}", "table": table.key,
                })
            scope = f"in schema {table.schema}; other schemas and application code were not searched"
            if area == "routines":
                counts = self.query(area, table.key, ROUTINE_COUNT_SQL, (table.schema,))
                total, readable = ((int(counts[0]["total"]), int(counts[0]["readable"])) if counts else (0, 0))
                self.check(area, INCOMPLETE, f"Name matches: {len(rows)}. Routine definitions readable: {readable} "
                           f"of {total} listed {scope}. Dynamic SQL cannot be seen.", table.key)
            else:
                self.check(area, INCOMPLETE, f"Name matches among the visible {kind} definitions: {len(rows)}. "
                           f"Searched {scope}.", table.key)

    def check_constraints(self, table: Table, columns: tuple[str, ...]) -> None:
        if self.out.server.series == "8.0" and (self.out.server.patch or 0) < 16:
            self.check("check_constraints", NOT_INSPECTED, "This server version does not list check "
                       "constraints.", table.key)
            return
        rows = self.query("check_constraints", table.key, CHECKS_SQL,
                          (_word_pattern(columns), table.schema, table.name))
        if rows is None:
            return
        rows, _ = self.bounded("check_constraints", table.key, rows)
        matched = [str(row["CONSTRAINT_NAME"]) for row in rows if row.get("mentions")]
        self.out.check_constraints.extend({"name": name, "table": table.key} for name in matched)
        self.check("check_constraints", INCOMPLETE, f"Check constraints naming an affected column: "
                   f"{len(matched)}. A text match on the visible constraints only.", table.key)

    # -- workload -------------------------------------------------------------

    def workload(self, tables: list[Table], connection: Any) -> None:
        if not self.out.server.performance_schema:
            self.check("workload", NOT_INSPECTED, "The Performance Schema is disabled or its state is unknown.")
            return
        uptime = self.query("index_usage", None, UPTIME_SQL, ())
        if uptime:
            value = str(uptime[0].get("Value", ""))
            self.out.uptime_seconds = int(value) if value.isdigit() else None
        instrument = self.query("metadata_locks", None, MDL_INSTRUMENT_SQL, ())
        instrumented = bool(instrument) and instrument[0].get("ENABLED") == "YES"
        for table in tables:
            rows = self.query("metadata_locks", table.key, MDL_SQL, (table.schema, table.name))
            if rows is not None:
                rows, _ = self.bounded("metadata_locks", table.key, rows)
                for row in rows:
                    self.out.metadata_locks.append({
                        "table": table.key, "lock_type": str(row["LOCK_TYPE"]),
                        "status": str(row["LOCK_STATUS"]), "duration": str(row["LOCK_DURATION"]),
                        "session_id": row.get("PROCESSLIST_ID"), "seconds_in_state": row.get("PROCESSLIST_TIME"),
                    })
                if rows:
                    self.check("metadata_locks", CONFIRMED,
                               f"{len(rows)} metadata locks held or requested by other sessions.", table.key)
                elif instrumented:
                    self.check("metadata_locks", NOT_FOUND,
                               "No metadata lock by another session at the moment it was read.", table.key)
                else:
                    self.check("metadata_locks", INCOMPLETE, "Metadata lock instrumentation could not be "
                               "confirmed as enabled, so an empty result shows nothing.", table.key)
            rows = self.query("index_usage", table.key, INDEX_IO_SQL, (table.schema, table.name))
            if rows:
                for row in rows:
                    self.out.index_io.append({
                        "table": table.key, "index": row.get("INDEX_NAME"),
                        "reads": int(row["COUNT_READ"]), "writes": int(row["COUNT_WRITE"]),
                    })
                self.check("index_usage", INCOMPLETE, "Counters cover only the time since the server "
                           "started or they were reset.", table.key)
            elif rows is not None:
                self.check("index_usage", INCOMPLETE, "No table I/O counters were returned.", table.key)
        for schema in sorted({table.schema for table in tables}):
            if schema != self.out.database:
                self.check("workload", NOT_INSPECTED, f"Lock waits and statement history are read for "
                           f"{self.out.database} only, not {schema}.")
        names = {table.name.lower(): table.key for table in tables if table.schema == self.out.database}
        if names:
            self.lock_waits_and_history(names, connection)

    def lock_waits_and_history(self, names: dict[str, str], connection: Any) -> None:
        if time.monotonic() >= self.deadline:
            raise _Stop
        waits = collect_lock_waits(connection, self.out.database)
        if waits["status"] in ("available", "no_lock_waits"):
            self.out.lock_waits = [wait for wait in waits["waits"] if wait["table"].lower() in names]
            if self.out.lock_waits:
                status = CONFIRMED
                detail = f"{len(self.out.lock_waits)} InnoDB lock waits on the affected tables when read."
            else:
                status, detail = NOT_FOUND, "No InnoDB lock wait on the affected tables at the moment it was read."
            if waits["more_waits"]:
                status, detail = INCOMPLETE, detail + " Only the first 20 waits in the schema were read."
            self.check("lock_waits", status, detail)
        else:
            self.check("lock_waits", _diagnostic_status(waits["status"]), "Lock waits could not be read.")
        if time.monotonic() >= self.deadline:
            raise _Stop
        history = collect_observed_performance(connection, self.out.database)
        if history["status"] in ("available", "no_observations"):
            for family in history["families"]:
                text = (family.get("digest_text") or "").lower()
                matched = [key for name, key in names.items() if f"`{name}`" in text]
                if matched:
                    self.out.digest_families.append({**family, "tables": matched})
            self.check("statement_history", INCOMPLETE,
                       f"{len(self.out.digest_families)} of the schema's top {history['limit']} statement "
                       "families by total time name an affected table. Other statements were not examined, "
                       "so this never shows that a table has no workload.")
        else:
            self.check("statement_history", _diagnostic_status(history["status"]),
                       "Statement history could not be read.")


def _diagnostic_status(status: str) -> str:
    return PERMISSION_DENIED if status == "insufficient_privileges" else NOT_INSPECTED


def _word_pattern(names: tuple[str, ...]) -> str:
    """A regular expression for any of the names as a whole word. Names were validated
    as plain identifiers, so "$" is the only character to escape."""
    alternatives = "|".join(name.replace("$", r"\$") for name in names)
    return rf"(?<![A-Za-z0-9_$])({alternatives})(?![A-Za-z0-9_$])"


_ROW_EVENTS = {"delete_rows": "delete", "update_rows": "update", "insert_rows": "insert"}
# Operations after which code or objects that name the table may stop working.
_BREAKS_NAMES = frozenset({"drop_column", "rename_column", "modify_column", "drop_table", "rename_table",
                           "drop_view"})


def resolve(table: TableName, database: str) -> tuple[str, str] | None:
    schema = table.schema or database
    if _IDENTIFIER.fullmatch(schema) and _IDENTIFIER.fullmatch(table.name):
        return schema, table.name
    return None


def inspect(connection: Any, database: str, change: Change, *, workload: bool = False) -> Inspection:
    """Inspect what the change touches. The caller opened the connection, confirmed it
    read-only, and closes it. Never raises; every shortfall is recorded as a check."""
    out = Inspection(database=database, collected_at=now())
    try:
        cursor = connection.cursor()
    except Exception:
        out.checks.append(Check("server", NOT_INSPECTED, "The database could not be queried."))
        return out
    collector = _Collector(cursor, out)
    try:
        if collector.server():
            _walk(collector, change, workload, connection)
    except _Stop:
        collector.check("inspection", INCOMPLETE, "Inspection stopped early (time limit or lost connection). "
                        "Anything not listed here was not inspected.")
    except Exception:
        collector.check("inspection", INCOMPLETE, "Inspection stopped on an unexpected response. "
                        "Anything not listed here was not inspected.")
    finally:
        try:
            cursor.close()
        except Exception:
            pass
    return out


def _walk(collector: _Collector, change: Change, workload: bool, connection: Any) -> None:
    out = collector.out
    by_table: dict[TableName, list] = {}
    for operation in change.operations:
        if operation.table is not None:
            by_table.setdefault(operation.table, []).append(operation)

    targets: list[Table] = []
    for index, (name, operations) in enumerate(by_table.items()):
        resolved = resolve(name, out.database)
        if resolved is None:
            collector.check("table", UNSUPPORTED, "A table name uses characters the map does not inspect.",
                            name.name)
            continue
        if index >= MAX_TARGETS:
            collector.check("traversal", NOT_INSPECTED, f"Only {MAX_TARGETS} target tables are inspected.",
                            name.name)
            continue
        table = collector.table(*resolved, detail=True)
        if table is None:
            continue
        out.targets[name] = table.key
        if table.status != CONFIRMED:
            continue
        kinds = {operation.kind for operation in operations}
        if str(table.info.get("TABLE_TYPE", "")).upper() == "VIEW":
            collector.check("view_target", UNSUPPORTED, "The statement names a view. The base tables behind it "
                            "were not followed, so their triggers and foreign keys are not on the map.", table.key)
            if kinds & _BREAKS_NAMES:
                collector.views(table, ())
                collector.text_search(table)
            continue
        targets.append(table)

        columns = tuple(dict.fromkeys(
            column for operation in operations if operation.kind != "add_column"
            for column in operation.columns if _IDENTIFIER.fullmatch(column)))
        for column in dict.fromkeys(column for operation in operations if operation.kind != "add_column"
                                    for column in operation.columns):
            if not _IDENTIFIER.fullmatch(column):
                collector.check("column_name", UNSUPPORTED, f"Stored code, views and check constraints were not "
                                f"searched for column {column}: its name has characters the map does not search "
                                "for.", table.key)
        if kinds <= set(_ROW_EVENTS):
            collector.triggers(table, ())
            for operation in operations:
                if operation.kind == "insert_rows":
                    collector.foreign_keys(table, direction="parents", depth=1)
                else:
                    collector.cascades(table, _ROW_EVENTS[operation.kind], operation.columns)
                    collector.foreign_keys(table, direction="parents", depth=1)
            continue
        collector.foreign_keys(table, direction="children", depth=1)
        collector.foreign_keys(table, direction="parents", depth=1)
        collector.triggers(table, columns)
        if kinds & (_BREAKS_NAMES | {"add_column"}):
            collector.views(table, columns if kinds & _BREAKS_NAMES else ())
            collector.text_search(table)
        if columns and kinds & {"drop_column", "rename_column", "modify_column"}:
            collector.check_constraints(table, columns)

    for name in change.reads:
        resolved = resolve(name, out.database)
        if resolved is not None:
            collector.table(*resolved, detail=False)

    if workload:
        collector.workload(targets, connection)
    else:
        collector.check("workload", NOT_INSPECTED, "Lock and workload observations were not requested.")
