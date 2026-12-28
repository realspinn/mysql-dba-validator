"""The Change Consequence Map: reading the statement, what an empty result may claim,
what is sent to MySQL, and both routes. No MySQL server is used here; the behaviour on
real servers is checked by tests_mysql/live_consequence_checks.py."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pymysql
import pytest
from fastapi.testclient import TestClient

import backend.main as backend_main
from backend import dependencies as dep
from backend.change_operations import TableName, describe_change
from backend.consequences import map_statement
from backend.db import READ_ONLY_CHECK_SQL, READ_ONLY_SESSION_SQL
from backend.ddl_rules import algorithm
from backend.parser import parse_sql
from tests.frontend_page import source
from tests.test_connector_remote_evidence import FakeServer, paired_client, remote_runtime

DB = "appdb"
SECRET = "pw-never-shown-3b1f"
MARKER = "submitted_marker_9c2e"


def change_of(sql):
    return describe_change(parse_sql(sql)[0])


# -- reading the statement ----------------------------------------------------

@pytest.mark.parametrize("sql, kinds", [
    ("ALTER TABLE t ADD COLUMN a INT", ["add_column"]),
    ("ALTER TABLE t DROP COLUMN a, ADD INDEX i (b)", ["drop_column", "add_index"]),
    ("ALTER TABLE t DROP FOREIGN KEY fk_a", ["drop_foreign_key"]),
    ("DROP INDEX i ON t", ["drop_index"]),
    ("DROP TABLE t", ["drop_table"]),
    ("TRUNCATE TABLE t", ["truncate_table"]),
    ("DELETE FROM t WHERE id = 1", ["delete_rows"]),
    ("UPDATE t SET a = 1 WHERE id = 1", ["update_rows"]),
])
def test_operations_are_read_from_the_statement(sql, kinds):
    change = change_of(sql)
    assert [operation.kind for operation in change.operations] == kinds
    assert all(operation.table == TableName(None, "t") for operation in change.operations)


def test_a_dropped_foreign_key_or_index_is_not_read_as_a_table():
    for sql in ("ALTER TABLE t DROP FOREIGN KEY fk_a", "DROP INDEX i ON t"):
        assert {operation.table.name for operation in change_of(sql).operations} == {"t"}


def test_an_unknown_clause_is_reported_not_guessed():
    change = change_of("ALTER TABLE t ADD COLUMN a INT, DISCARD TABLESPACE")
    assert change.unsupported or not change.operations


@pytest.mark.parametrize("kind, series, patch, expected", [
    ("add_column", "8.4", 3, "INSTANT"),
    ("add_column", "8.0", 11, "INPLACE"),
    ("drop_column", "8.0", 28, "INPLACE"),
    ("drop_column", "8.0", 29, "INSTANT"),
])
def test_documented_algorithm_follows_the_minor_version(kind, series, patch, expected):
    operation = change_of(f"ALTER TABLE t {'ADD COLUMN a INT' if kind == 'add_column' else 'DROP COLUMN a'}").operations[0]
    name, _ = algorithm(operation, series=series, patch=patch, table_info={}, column=None)
    assert name.lower().startswith(expected.lower())


# -- grants and versions ------------------------------------------------------

def test_global_grants_prove_sight_and_a_revoke_removes_it():
    full = dep.parse_grants(["GRANT SELECT, SHOW VIEW ON *.* TO `u`@`%`"])
    assert full.everywhere({"SELECT"}) and full.everywhere({"SHOW VIEW"})
    revoked = dep.parse_grants(["GRANT SELECT ON *.* TO `u`@`%`", "REVOKE SELECT ON `x`.* FROM `u`@`%`"])
    assert not revoked.everywhere({"SELECT"}) and not revoked.on_schema("y", {"SELECT"})


@pytest.mark.parametrize("line", [
    "GRANT SELECT ON `appdb%`.* TO `u`@`%`",
    "GRANT SELECT (`id`) ON `appdb`.`orders` TO `u`@`%`",
    "GRANT `reader`@`%` TO `u`@`%`",
    "GRANT USAGE ON *.* TO `u`@`%`",
])
def test_grants_that_do_not_cover_a_whole_table(line):
    assert not dep.parse_grants([line]).on_table("appdb", "orders", {"SELECT"})


@pytest.mark.parametrize("lines", [[], ["SOMETHING ELSE"]])
def test_unreadable_grants_prove_nothing(lines):
    assert not dep.parse_grants(lines).everywhere({"SELECT"})


@pytest.mark.parametrize("version, comment, flavor, series", [
    ("8.4.13", "MySQL Community Server", "mysql", "8.4"),
    ("8.0.45", "", "mysql", "8.0"),
    ("9.1.0", "", "mysql", None),
    ("5.7.44", "", "mysql", None),
    ("10.11.6-MariaDB", "", "mariadb", None),
    ("odd", "", "unknown", None),
])
def test_version_support(version, comment, flavor, series):
    server = dep.parse_version(version, comment)
    assert (server.flavor, server.series) == (flavor, series)


# -- the collector against a scripted server ----------------------------------

PRIVILEGED = ["GRANT SELECT, SHOW VIEW, TRIGGER, EVENT ON *.* TO `u`@`%`"]


def table_row(name="orders", engine="InnoDB"):
    return {"TABLE_SCHEMA": DB, "TABLE_NAME": name, "TABLE_TYPE": "BASE TABLE", "ENGINE": engine,
            "ROW_FORMAT": "Dynamic", "CREATE_OPTIONS": "", "TABLE_ROWS": 10, "DATA_LENGTH": 16384, "INDEX_LENGTH": 0}


class MapServer:
    def __init__(self, *, version="8.4.13", read_only=1, grants=PRIVILEGED, errors=None, answers=None):
        self.version, self.read_only, self.grants = version, read_only, grants
        self.errors, self.answers = errors or {}, answers or {}
        self.executed = []

    def rows_for(self, sql, args):
        if sql in self.errors:
            raise self.errors[sql]
        if sql == dep.VERSION_SQL:
            return [{"version": self.version, "version_comment": "", "transaction_read_only": self.read_only}]
        if sql == dep.SETTINGS_SQL:
            return [{"lower_case_table_names": 0, "performance_schema": 1}]
        if sql == dep.GRANTS_SQL:
            return [{"Grants": line} for line in self.grants]
        if sql == dep.TABLE_SQL:
            return [table_row(args[1])]
        return self.answers.get(sql, [])


class Cursor:
    def __init__(self, server):
        self.server, self.rows = server, []

    def execute(self, sql, args=None):
        self.server.executed.append((sql, args))
        self.rows = self.server.rows_for(sql, args)

    def fetchmany(self, size):
        return self.rows[:size]

    def close(self):
        pass


class Connection:
    def __init__(self, server):
        self.server, self.closed = server, 0

    def cursor(self):
        return Cursor(self.server)

    def close(self):
        self.closed += 1


def mapped(sql, server, **options):
    return map_statement(parse_sql(sql), 0, Connection(server), DB, **options)


def statuses(result, area):
    return {check["status"] for check in result["checks"] if check["area"] == area}


DROP = "ALTER TABLE orders DROP COLUMN note"


@pytest.mark.parametrize("area", ["foreign_keys_referencing", "views", "triggers"])
def test_an_empty_result_is_not_found_only_when_the_grants_prove_it(area):
    assert statuses(mapped(DROP, MapServer()), area) == {"not_found"}
    limited = MapServer(grants=["GRANT SELECT ON `appdb`.* TO `u`@`%`"])
    assert statuses(mapped(DROP, limited), area) == {"incomplete"}


@pytest.mark.parametrize("grants", [
    ["GRANT SELECT ON *.* TO `u`@`%`"], ["GRANT SHOW VIEW ON *.* TO `u`@`%`"],
    [*PRIVILEGED, "REVOKE SELECT ON `x`.* FROM `u`@`%`"], ["unreadable"],
])
def test_views_are_never_proven_absent_without_both_grants(grants):
    assert statuses(mapped(DROP, MapServer(grants=grants)), "views") == {"incomplete"}


def test_every_statement_sent_is_fixed_and_none_holds_the_submitted_sql():
    server = MapServer()
    result = mapped(f"UPDATE orders SET note = '{MARKER}' WHERE id = 1", server, workload=False)
    assert result["source"] == "database"
    assert all(sql in dep.FIXED_SQL for sql, _ in server.executed)
    assert MARKER not in repr(server.executed)


@pytest.mark.parametrize("server", [
    MapServer(version="10.11.6-MariaDB"), MapServer(version="5.7.44"), MapServer(read_only=0),
])
def test_nothing_past_the_version_query_on_an_unsupported_or_writable_session(server):
    result = mapped(DROP, server)
    assert [sql for sql, _ in server.executed] == [dep.VERSION_SQL]
    assert not statuses(result, "foreign_keys_referencing")
    assert result["gaps"]


def test_a_lost_connection_stops_and_is_recorded():
    server = MapServer(errors={dep.FK_CHILDREN_SQL: pymysql.err.OperationalError(2013, "lost")})
    result = mapped(DROP, server)
    assert statuses(result, "inspection") == {"incomplete"}
    assert server.executed[-1][0] == dep.FK_CHILDREN_SQL


def test_a_refused_source_is_reported_and_the_rest_is_still_read():
    server = MapServer(errors={dep.VIEWS_SQL: pymysql.err.OperationalError(1142, "denied")})
    result = mapped(DROP, server)
    assert statuses(result, "views") == {"permission_denied"}
    assert statuses(result, "triggers") == {"not_found"}


def test_the_deadline_stops_the_inspection(monkeypatch):
    monkeypatch.setattr(dep, "DEADLINE_SECONDS", -1.0)
    server = MapServer()
    result = mapped(DROP, server)
    assert server.executed == [] and statuses(result, "inspection") == {"incomplete"}


def test_server_error_text_and_grant_text_are_never_returned():
    server = MapServer(errors={dep.VIEWS_SQL: pymysql.err.OperationalError(1142, "for user 'secret_user'")})
    text = repr(mapped(DROP, server))
    assert "secret_user" not in text and "GRANT " not in text


def test_a_foreign_key_cycle_terminates():
    def rows(child, parent):
        return {"CONSTRAINT_SCHEMA": DB, "CONSTRAINT_NAME": f"fk_{child}", "TABLE_SCHEMA": DB, "TABLE_NAME": child,
                "COLUMN_NAME": "x", "REFERENCED_TABLE_SCHEMA": DB, "REFERENCED_TABLE_NAME": parent,
                "REFERENCED_COLUMN_NAME": "id", "DELETE_RULE": "CASCADE", "UPDATE_RULE": "NO ACTION"}

    class Cycle(MapServer):
        def rows_for(self, sql, args):
            if sql == dep.FK_CHILDREN_SQL:
                return [rows("b", "a")] if args[1] == "a" else [rows("a", "b")]
            return super().rows_for(sql, args)

    result = mapped("DELETE FROM a WHERE id = 1", Cycle())
    assert result["status"] == "mapped"
    assert {"Rows in appdb.b are deleted", "Rows in appdb.a are deleted"} <= {c["title"] for c in result["consequences"]}


# -- the map itself -----------------------------------------------------------

def test_sql_only_map_claims_nothing_about_a_database():
    result = map_statement(parse_sql(DROP), 0)
    assert result["source"] == "sql_only" and result["server"] is None
    assert all(c["effect"] != "observed" and c["relationship"] != "confirmed" for c in result["consequences"])
    assert {"database", "application", "replication", "data"} <= {gap["area"] for gap in result["gaps"]}


@pytest.mark.parametrize("sql", ["REPLACE INTO t VALUES (1)", "RENAME TABLE a TO b", "DROP DATABASE d"])
def test_an_unmapped_statement_says_so_and_reads_nothing(sql):
    server = MapServer()
    result = mapped(sql, server)
    assert result["status"] == "not_mapped" and result["gaps"]
    assert server.executed == []


def test_an_earlier_use_means_no_database_is_read():
    server = MapServer()
    result = map_statement(parse_sql("USE other; DROP TABLE orders"), 1, Connection(server), DB)
    assert server.executed == [] and result["source"] == "sql_only"


def test_every_consequence_carries_evidence_and_a_known_state():
    result = mapped(DROP, MapServer())
    known = {item["id"] for item in result["evidence"]}
    for item in result["consequences"]:
        assert item["evidence"] and set(item["evidence"]) <= known, item["title"]
        assert item["relationship"] in {"confirmed", "possible", "statement"}
        assert item["effect"] in {"documented", "possible", "observed"}
    assert not {"score", "risk_level", "confidence"} & set(result)


# -- local route --------------------------------------------------------------

PATH = "/api/consequence-map"
LOGIN = {"host": "127.0.0.1", "port": 3306, "username": "local_dba", "password": SECRET, "database": DB}
BODY = {"sql": DROP, "statement": 1, **LOGIN}


@pytest.fixture
def local(monkeypatch):
    server = MapServer()
    connection = Connection(server)
    opened = []

    def fake_open(profile, database, **_):
        opened.append((profile.host, database))
        return connection, None

    monkeypatch.setattr(backend_main, "open_evidence_connection", fake_open)
    return TestClient(backend_main.app, base_url="http://127.0.0.1:8420"), server, connection, opened


def test_local_route_maps_on_one_connection_and_closes_it(local, caplog):
    client, server, connection, opened = local
    with caplog.at_level(logging.DEBUG):
        response = client.post(PATH, json=BODY)
    assert response.status_code == 200 and response.json()["connection"] == "connected"
    assert opened == [("127.0.0.1", DB)] and connection.closed == 1
    assert SECRET not in response.text and SECRET not in caplog.text
    assert DROP not in caplog.text


def test_local_route_without_a_login_opens_no_connection(local):
    client, server, _, opened = local
    response = client.post(PATH, json={"sql": DROP, "statement": 1})
    assert response.json()["connection"] == "not_attempted" and opened == [] and server.executed == []


@pytest.mark.parametrize("change, expected", [
    ({"database": "a`; DROP"}, "invalid_database"),
    ({"host": "203.0.113.10"}, "local_only_target_required"),
    ({"port": 3307}, "local_only_target_required"),
    ({"statement": 2}, "statement_not_found"),
])
def test_local_route_refuses_before_any_connection(local, change, expected):
    client, server, _, opened = local
    body = client.post(PATH, json={**BODY, **change}).json()
    assert expected in (body.get("error"), body.get("error_code"))
    assert opened == [] and server.executed == []


@pytest.mark.parametrize("extra", [{"query": "SELECT 1"}, {"mode": "company"}, {"statement": 0}])
def test_local_route_refuses_extra_or_invalid_fields(local, extra):
    client, _, _, opened = local
    assert client.post(PATH, json={**BODY, **extra}).status_code == 422 and opened == []


def test_validation_is_unchanged_and_never_reads_dependencies(local):
    _, server, _, opened = local
    before = backend_main.validate(backend_main.ValidateRequest(sql=DROP))
    map_statement(parse_sql(DROP), 0)
    after = backend_main.validate(backend_main.ValidateRequest(sql=DROP))
    for result in (before, after):
        assert not {"consequences", "gaps", "nodes"} & set(result)
    assert before == after
    assert opened == [] and server.executed == []


# -- company route (connector) ------------------------------------------------

COMPANY_PATH = "/company/targets/t1/consequence-map"


class CompanyServer(FakeServer):
    def __init__(self, map_server=None, **kwargs):
        super().__init__(**kwargs)
        self.map_server = map_server or MapServer()

    def rows_for(self, sql, args):
        if sql in dep.FIXED_SQL:
            self.executed.append((sql, args))
            return self.map_server.rows_for(sql, args)
        return super().rows_for(sql, args)


def company(monkeypatch, server):
    runtime, connects = remote_runtime(monkeypatch, server)
    client, headers = paired_client(runtime)
    login = {"username": "remote_dba", "password": SECRET}
    assert client.post("/company/targets/t1/databases", headers=headers, json=login).status_code == 200
    return runtime, client, headers, connects, {"database": DB, "sql": DROP, "statement": 1, **login}


def test_company_route_maps_after_the_existing_gates(monkeypatch, caplog):
    server = CompanyServer()
    _, client, headers, connects, body = company(monkeypatch, server)
    with caplog.at_level(logging.DEBUG):
        response = client.post(COMPANY_PATH, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["connection"] == "connected"
    executed = [sql for sql, _ in server.executed]
    tail = executed[executed.index(READ_ONLY_SESSION_SQL, executed.index("SHOW DATABASES")):]
    assert tail[:3] == [READ_ONLY_SESSION_SQL, READ_ONLY_CHECK_SQL, dep.VERSION_SQL]
    assert all(sql in dep.FIXED_SQL for sql in tail[2:])
    assert connects[-1]["database"] == DB
    assert SECRET not in response.text and SECRET not in caplog.text and DROP not in caplog.text


@pytest.mark.parametrize("change, code", [
    ({"statement": 5}, "statement_not_found"),
    ({"sql": "   "}, "invalid_sql"),
    ({"database": "a`b"}, "invalid_database"),
    ({"extra": 1}, "invalid_consequence_map_request"),
])
def test_company_route_refuses_before_connecting(monkeypatch, change, code):
    server = CompanyServer()
    _, client, headers, connects, body = company(monkeypatch, server)
    before = len(connects)
    response = client.post(COMPANY_PATH, headers=headers, json={**body, **change})
    assert response.status_code == 400 and response.json()["error_code"] == code, response.text
    assert len(connects) == before


def test_company_route_requires_approval_session_and_origin(monkeypatch):
    server = CompanyServer()
    runtime, client, headers, connects, body = company(monkeypatch, server)
    before = len(connects)
    for bad in ({**headers, "Authorization": ""}, {**headers, "Origin": "https://evil.example"}):
        assert client.post(COMPANY_PATH, headers=bad, json=body).status_code in (401, 403)
    runtime.company_targets.targets["t1"].approval_state = "needs_reapproval"
    assert client.post(COMPANY_PATH, headers=headers, json=body).status_code == 409
    assert len(connects) == before


# -- page ---------------------------------------------------------------------

def test_the_online_demo_offers_no_map():
    app = source("app/App.tsx")
    assert "PUBLIC_DEMO ? ['dashboard', 'review'] :" in app
    assert "onMap={PUBLIC_DEMO ? undefined : openMap}" in app


def test_the_page_sends_the_map_request_only_from_an_explicit_action():
    hook = source("features/consequence/useConsequenceMap.ts")
    view = source("features/consequence/ConsequenceMapView.tsx")
    assert "useEffect" not in hook
    assert "localConsequenceMap" not in view and "remoteConsequenceMap" not in view
    assert "including objects in other schemas that this login can see" in view


# -- the map stays out of validation and scoring -------------------------------

@pytest.mark.parametrize("module, allowed", [
    ("consequences", ["main.py", "server.py"]),
    ("dependencies", ["consequences.py"]),
    ("change_operations", ["consequences.py", "ddl_rules.py", "dependencies.py"]),
    ("ddl_rules", ["consequences.py"]),
])
def test_no_scoring_or_result_module_imports_the_map(module, allowed):
    root = Path(__file__).resolve().parent.parent
    importers = set()
    for path in [*(root / "backend").glob("*.py"), *(root / "connector").glob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{alias.name}" for alias in node.names]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            if any(name.split(".")[-1] == module for name in names):
                importers.add(path.name)
    assert sorted(importers) == allowed


def test_company_route_bounds_the_request_size_before_connecting(monkeypatch):
    server = CompanyServer()
    _, client, headers, connects, body = company(monkeypatch, server)
    before = len(connects)
    response = client.post(COMPANY_PATH, headers=headers, json={**body, "sql": "x" * 3_000_000})
    assert response.status_code in (400, 413)
    assert len(connects) == before


def test_company_route_accepts_a_statement_longer_than_the_diagnostic_limit(monkeypatch):
    server = CompanyServer()
    _, client, headers, _, body = company(monkeypatch, server)
    sql = "UPDATE orders SET note = '" + "a" * 20_000 + "' WHERE id = 1"
    response = client.post(COMPANY_PATH, headers=headers, json={**body, "sql": sql})
    assert response.status_code == 200, response.text


# -- what the map must not claim ----------------------------------------------

class ViewServer(MapServer):
    def rows_for(self, sql, args):
        if sql == dep.TABLE_SQL:
            return [{**table_row(args[1]), "TABLE_TYPE": "VIEW", "ENGINE": None}]
        return super().rows_for(sql, args)


@pytest.mark.parametrize("sql", ["DELETE FROM v_orders WHERE id = 1", "UPDATE v_orders SET note = 'x' WHERE id = 1"])
def test_a_row_change_through_a_view_never_reports_base_dependencies_as_absent(sql):
    result = mapped(sql, ViewServer())
    assert result["status"] == "partial"
    assert "view_target" in {gap["area"] for gap in result["gaps"]}
    assert not statuses(result, "triggers") and not statuses(result, "foreign_keys_referencing")


def titles(result):
    return [item["title"] for item in result["consequences"]]


@pytest.mark.parametrize("sql", [
    "ALTER TABLE t ADD COLUMN a INT, ADD INDEX ia (a)",
    "ALTER TABLE t ADD COLUMN a INT, ADD COLUMN b INT",
])
def test_no_single_clause_algorithm_is_claimed_for_a_combined_alter(sql):
    result = mapped(sql, MapServer())
    execution = [title for title in titles(result) if ": " in title]
    assert execution and all(title.endswith("DEPENDS") for title in execution), execution


def column_server(column_type, column="c", indexes=()):
    return MapServer(answers={
        dep.COLUMNS_SQL: [{"COLUMN_NAME": column, "COLUMN_TYPE": column_type, "IS_NULLABLE": "YES", "EXTRA": "",
                           "CHARACTER_SET_NAME": None, "GENERATION_EXPRESSION": ""}],
        dep.INDEXES_SQL: [{"INDEX_NAME": name, "COLUMN_NAME": column, "SEQ_IN_INDEX": 1, "NON_UNIQUE": 1,
                           "INDEX_TYPE": "BTREE"} for name in indexes]})


def test_dropping_an_indexed_column_is_not_reported_instant():
    result = mapped("ALTER TABLE t DROP COLUMN c", column_server("int", indexes=["ix_c"]))
    assert "Drop column c: INPLACE, rebuild" in titles(result)


@pytest.mark.parametrize("old, definition, expected", [
    ("int", "INT(11)", "DEPENDS"), ("int", "INTEGER", "DEPENDS"), ("enum('a')", "ENUM('a','b')", "DEPENDS"),
    ("varchar(20)", "VARCHAR(20) CHARACTER SET latin1 NOT NULL", "DEPENDS"), ("decimal(10,0)", "DECIMAL", "DEPENDS"),
    ("int", "BIGINT", "COPY"), ("int", "INT UNSIGNED", "COPY"),
])
def test_modify_column_claims_a_copy_only_for_a_certain_type_change(old, definition, expected):
    result = mapped(f"ALTER TABLE t MODIFY c {definition}", column_server(old))
    assert any(title.startswith("Modify column c") and title.endswith(expected) for title in titles(result)), \
        titles(result)


def test_a_column_name_that_cannot_be_searched_is_a_gap():
    result = mapped("ALTER TABLE t DROP COLUMN `a-b`", column_server("int", column="a-b"))
    assert "column_name" in {gap["area"] for gap in result["gaps"]} and result["status"] == "partial"


def test_check_constraint_inspection_always_leaves_a_record():
    assert statuses(mapped("ALTER TABLE t DROP COLUMN c", column_server("int")), "check_constraints") == {"incomplete"}
    old = MapServer(version="8.0.15")
    assert statuses(mapped("ALTER TABLE t DROP COLUMN c", old), "check_constraints") == {"not_inspected"}


def fk_row(child, parent, name, column="order_id"):
    return {"CONSTRAINT_SCHEMA": DB, "CONSTRAINT_NAME": name, "TABLE_SCHEMA": DB, "TABLE_NAME": child,
            "COLUMN_NAME": column, "REFERENCED_TABLE_SCHEMA": DB, "REFERENCED_TABLE_NAME": parent,
            "REFERENCED_COLUMN_NAME": "id", "DELETE_RULE": "NO ACTION", "UPDATE_RULE": "NO ACTION"}


class KidServer(MapServer):
    def rows_for(self, sql, args):
        if sql == dep.FK_CHILDREN_SQL:
            return [fk_row("kid", "par", "fk_kid")] if args[1] == "par" else []
        if sql == dep.FK_PARENTS_SQL:
            return [fk_row("kid", "par", "fk_kid")] if args[1] == "kid" else []
        return super().rows_for(sql, args)


def test_a_table_or_key_dropped_in_the_same_statement_is_not_a_blocker():
    assert f"{DB}.kid references this table" in titles(mapped("DROP TABLE par", KidServer()))
    assert not any("references this table" in title for title in titles(mapped("DROP TABLE par, kid", KidServer())))
    alone = mapped("ALTER TABLE kid DROP COLUMN order_id", KidServer())
    assert "order_id is part of foreign key fk_kid" in titles(alone)
    together = mapped("ALTER TABLE kid DROP FOREIGN KEY fk_kid, DROP COLUMN order_id", KidServer())
    assert "order_id is part of foreign key fk_kid" not in titles(together)


@pytest.mark.parametrize("sql, name", [
    ("ALTER TABLE t DROP CONSTRAINT ck_t", "ck_t"), ("ALTER TABLE t DROP CHECK ck_t", "ck_t"),
])
def test_a_dropped_constraint_states_what_is_lost_and_what_is_unknown(sql, name):
    result = mapped(sql, MapServer())
    assert f"Constraint {name} is removed" in titles(result)
    assert "ddl_behaviour" in {gap["area"] for gap in result["gaps"]} and result["status"] == "partial"


def test_an_added_check_constraint_is_reported_as_not_mapped():
    result = mapped("ALTER TABLE t ADD CONSTRAINT ck_t CHECK (c > 0)", MapServer())
    assert result["status"] == "not_mapped" and "statement" in {gap["area"] for gap in result["gaps"]}
