"""The consequence map against a real, disposable MySQL server.

Run only by name, against a throwaway server whose root has an empty password:

    MDV_MAP_MYSQL_PORT=3390 python -m pytest tests_mysql/live_consequence_checks.py

It creates and drops the schemas mdv_map and mdv_other and some accounts, so it refuses
port 3306 and any server that already has those schemas. The file name does not match
test_*.py, so a plain `python -m pytest` never collects it.

Two things are checked: what the map reports to logins with different privileges, and
that the MySQL behaviour the map states is what this server does.
"""

from __future__ import annotations

import os

import pymysql
import pytest

from backend.consequences import map_statement
from backend.db import enforce_read_only_session
from backend.parser import parse_sql

PORT = int(os.environ.get("MDV_MAP_MYSQL_PORT", "0") or 0)
PASSWORD = "map-live-only-pw-1"

FIXTURE = """
CREATE DATABASE mdv_map;
CREATE DATABASE mdv_other;
CREATE TABLE mdv_map.customers (id INT PRIMARY KEY, name VARCHAR(50));
CREATE TABLE mdv_map.orders (id INT PRIMARY KEY, customer_id INT, note VARCHAR(20), qty INT,
  KEY ix_customer (customer_id), KEY ix_note_qty (note, qty), CONSTRAINT ck_qty CHECK (qty >= 0),
  CONSTRAINT fk_orders_customer FOREIGN KEY (customer_id) REFERENCES mdv_map.customers (id) ON DELETE CASCADE);
CREATE TABLE mdv_map.items (id INT PRIMARY KEY, order_id INT,
  CONSTRAINT fk_items_order FOREIGN KEY (order_id) REFERENCES mdv_map.orders (id) ON DELETE CASCADE);
CREATE TABLE mdv_other.refunds (id INT PRIMARY KEY, order_id INT,
  CONSTRAINT fk_refunds_order FOREIGN KEY (order_id) REFERENCES mdv_map.orders (id));
CREATE TABLE mdv_map.lonely (id INT PRIMARY KEY, v INT);
CREATE TABLE mdv_map.cyc_a (id INT PRIMARY KEY, b_id INT);
CREATE TABLE mdv_map.cyc_b (id INT PRIMARY KEY, a_id INT,
  CONSTRAINT fk_b_a FOREIGN KEY (a_id) REFERENCES mdv_map.cyc_a (id) ON DELETE CASCADE);
ALTER TABLE mdv_map.cyc_a ADD CONSTRAINT fk_a_b FOREIGN KEY (b_id) REFERENCES mdv_map.cyc_b (id) ON DELETE CASCADE;
CREATE TABLE mdv_map.audit (id INT AUTO_INCREMENT PRIMARY KEY, what VARCHAR(100));
CREATE VIEW mdv_map.v_orders AS SELECT id, note FROM mdv_map.orders;
CREATE VIEW mdv_map.v_orders_top AS SELECT id FROM mdv_map.v_orders;
CREATE VIEW mdv_other.v_cross AS SELECT qty FROM mdv_map.orders;
CREATE TRIGGER mdv_map.trg_orders_bu BEFORE UPDATE ON mdv_map.orders FOR EACH ROW SET NEW.note = NEW.note;
CREATE TRIGGER mdv_map.trg_audit_ai AFTER INSERT ON mdv_map.audit FOR EACH ROW
  UPDATE mdv_map.orders SET qty = qty WHERE id = NEW.id;
CREATE PROCEDURE mdv_map.p_orders() SELECT note FROM mdv_map.orders;
INSERT INTO mdv_map.customers VALUES (1, 'a');
INSERT INTO mdv_map.orders VALUES (1, 1, 'x', 1)
"""

ACCOUNTS = {
    "map_full": ["GRANT SELECT, SHOW VIEW, TRIGGER, EVENT ON *.* TO map_full",
                 "GRANT SELECT ON performance_schema.* TO map_full", "GRANT PROCESS ON *.* TO map_full"],
    "map_schema": ["GRANT SELECT ON mdv_map.* TO map_schema"],
    "map_table": ["GRANT SELECT ON mdv_map.orders TO map_table"],
    "map_role": ["GRANT map_reader TO map_role", "SET DEFAULT ROLE map_reader TO map_role"],
    "map_select": ["GRANT SELECT ON *.* TO map_select"],
    "map_show_view": ["GRANT SHOW VIEW ON *.* TO map_show_view", "GRANT SELECT ON mdv_map.* TO map_show_view"],
}


def admin(database=None):
    return pymysql.connect(host="127.0.0.1", port=PORT, user="root", password="", database=database,
                           autocommit=True, cursorclass=pymysql.cursors.DictCursor, connect_timeout=5)


def run(sql, database="mdv_map"):
    with admin(database) as connection, connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchall()


@pytest.fixture(scope="module", autouse=True)
def server():
    if PORT in (0, 3306):
        pytest.fail("Set MDV_MAP_MYSQL_PORT to a disposable server that is not on 3306.", pytrace=False)
    existing = run("SHOW DATABASES LIKE 'mdv\\_%'", database=None)
    if existing:
        pytest.fail("mdv_* schemas already exist on this server; refusing to touch them.", pytrace=False)
    with admin() as connection, connection.cursor() as cursor:
        for statement in FIXTURE.split(";\n"):
            cursor.execute(statement)
        cursor.execute("CREATE ROLE map_reader")
        cursor.execute("GRANT SELECT ON mdv_map.* TO map_reader")
        for user, grants in ACCOUNTS.items():
            cursor.execute(f"CREATE USER {user} IDENTIFIED BY '{PASSWORD}'")
            for grant in grants:
                cursor.execute(grant)
    yield
    with admin() as connection, connection.cursor() as cursor:
        for statement in ("DROP DATABASE mdv_other", "DROP DATABASE mdv_map", "DROP ROLE map_reader",
                          *(f"DROP USER {user}" for user in ACCOUNTS)):
            cursor.execute(statement)


def mapped(sql, user="map_full", **options):
    connection = pymysql.connect(host="127.0.0.1", port=PORT, user=user, password=PASSWORD, database="mdv_map",
                                 autocommit=True, cursorclass=pymysql.cursors.DictCursor, read_timeout=10)
    try:
        read_only = enforce_read_only_session(connection)
        assert read_only is not None
        return map_statement(parse_sql(sql), 0, read_only, "mdv_map", **options)
    finally:
        connection.close()


def statuses(result, area, table="mdv_map.orders"):
    return {check["status"] for check in result["checks"] if check["area"] == area and check["table"] == table}


def labels(result, kind):
    return {node["label"] for node in result["nodes"] if node["kind"] == kind}


def titles(result):
    return [item["title"] for item in result["consequences"]]


DROP_NOTE = "ALTER TABLE orders DROP COLUMN note"


def test_privileged_login_finds_every_dependency():
    result = mapped(DROP_NOTE)
    assert result["status"] == "mapped"
    assert {"mdv_map.items", "mdv_other.refunds", "mdv_map.customers"} <= labels(result, "table")
    assert labels(result, "view") == {"mdv_map.v_orders", "mdv_map.v_orders_top", "mdv_other.v_cross"}
    assert "mdv_map.trg_orders_bu" in labels(result, "trigger")
    assert "mdv_map.p_orders" in labels(result, "procedure")
    for area in ("foreign_keys_referencing", "views", "triggers", "foreign_keys_declared"):
        assert statuses(result, area) == {"confirmed"}, area
    assert "Dropping note can break view mdv_map.v_orders" in titles(result)
    assert not any("can break view mdv_other.v_cross" in title for title in titles(result))
    assert "Index ix_note_qty contains note" in titles(result)
    assert "Trigger mdv_map.trg_orders_bu names note" in titles(result)


def test_empty_is_not_found_only_with_the_privilege_to_see():
    proven = mapped("ALTER TABLE lonely DROP COLUMN v")
    for area in ("foreign_keys_referencing", "views", "triggers"):
        assert statuses(proven, area, "mdv_map.lonely") == {"not_found"}, area
    limited = mapped("ALTER TABLE lonely DROP COLUMN v", "map_schema")
    for area in ("foreign_keys_referencing", "views", "triggers"):
        assert statuses(limited, area, "mdv_map.lonely") == {"incomplete"}, area


def test_schema_select_login_is_told_what_it_cannot_see():
    result = mapped(DROP_NOTE, "map_schema")
    assert "mdv_other.refunds" not in labels(result, "table")
    assert "mdv_other.v_cross" not in labels(result, "view")
    assert not labels(result, "trigger")
    for area in ("foreign_keys_referencing", "views", "triggers"):
        assert statuses(result, area) == {"incomplete"}, area
    gap_areas = {gap["area"] for gap in result["gaps"]}
    assert {"triggers", "views", "foreign_keys_referencing", "routines"} <= gap_areas


def test_table_and_role_logins_never_report_not_found_for_hidden_objects():
    for user in ("map_table", "map_role"):
        result = mapped(DROP_NOTE, user)
        for area in ("foreign_keys_referencing", "views", "triggers"):
            assert "not_found" not in statuses(result, area), (user, area)


def test_views_are_proven_absent_only_with_global_select_and_show_view():
    for user in ("map_select", "map_show_view"):
        hidden = mapped(DROP_NOTE, user)
        assert statuses(hidden, "views") <= {"incomplete"}, user
        empty = mapped("ALTER TABLE lonely DROP COLUMN v", user)
        assert statuses(empty, "views", "mdv_map.lonely") == {"incomplete"}, user


def test_a_global_select_login_sees_cross_schema_foreign_keys():
    result = mapped(DROP_NOTE, "map_select")
    assert "mdv_other.refunds" in labels(result, "table")
    assert statuses(result, "foreign_keys_referencing") == {"confirmed"}


def test_partial_revoke_removes_proof():
    run("SET GLOBAL partial_revokes = ON", None)
    try:
        run("REVOKE SELECT ON mdv_other.* FROM map_full", None)
        result = mapped("ALTER TABLE lonely DROP COLUMN v")
        assert statuses(result, "views", "mdv_map.lonely") == {"incomplete"}
    finally:
        run("GRANT SELECT ON mdv_other.* TO map_full", None)
        run("SET GLOBAL partial_revokes = OFF", None)


def test_cycles_and_cascades_terminate():
    result = mapped("DELETE FROM cyc_a WHERE id = 1")
    assert result["status"] == "mapped"
    assert {"Rows in mdv_map.cyc_b are deleted", "Rows in mdv_map.cyc_a are deleted"} <= set(titles(result))


def test_delete_follows_cascades_and_shows_blockers():
    result = mapped("DELETE FROM customers WHERE id = 1")
    assert "Rows in mdv_map.orders are deleted" in titles(result)
    assert "Rows in mdv_map.items are deleted" in titles(result)
    assert "mdv_other.refunds can block the DELETE" in titles(result)


def test_workload_sees_another_sessions_metadata_lock():
    holder = admin("mdv_map")
    try:
        holder.autocommit(False)
        with holder.cursor() as cursor:
            cursor.execute("SELECT * FROM orders WHERE id = 1")
        result = mapped(DROP_NOTE, workload=True)
        assert statuses(result, "metadata_locks") == {"confirmed"}
        assert "Other sessions held metadata locks on mdv_map.orders" in titles(result)
    finally:
        holder.rollback()
        holder.close()
    result = mapped(DROP_NOTE, workload=True)
    assert statuses(result, "metadata_locks") == {"not_found"}


def test_workload_without_performance_schema_privileges_is_a_gap():
    result = mapped(DROP_NOTE, "map_schema", workload=True)
    assert statuses(result, "metadata_locks") == {"permission_denied"}


def test_definitions_are_never_returned():
    text = str(mapped(DROP_NOTE))
    for fragment in ("SET NEW.note", "SELECT note FROM", "UPDATE mdv_map.orders SET qty", "GRANT "):
        assert fragment not in text


# -- the behaviour the map states, on this server ------------------------------

def fails(sql, database="mdv_map"):
    with pytest.raises(pymysql.err.MySQLError) as error:
        run(sql, database)
    return error.value.args[0]


@pytest.fixture
def scratch():
    run("CREATE TABLE scratch (id INT PRIMARY KEY, v VARCHAR(10), n INT, KEY ix_v (v))")
    run("INSERT INTO scratch VALUES (1, 'a', NULL)")
    yield
    run("DROP TABLE IF EXISTS scratch, scratch2")


def test_stated_algorithms_are_accepted(scratch):
    run("ALTER TABLE scratch ADD COLUMN a VARCHAR(255) NOT NULL, ALGORITHM=INSTANT")
    run("ALTER TABLE scratch ADD COLUMN b INT AFTER id, ALGORITHM=INSTANT")
    run("ALTER TABLE scratch RENAME COLUMN b TO c, ALGORITHM=INSTANT")
    run("ALTER TABLE scratch DROP COLUMN c, ALGORITHM=INSTANT")
    run("ALTER TABLE scratch ADD INDEX ix_n (n), ALGORITHM=INPLACE, LOCK=NONE")
    run("ALTER TABLE scratch DROP INDEX ix_n, ALGORITHM=INPLACE, LOCK=NONE")
    fails("ALTER TABLE scratch MODIFY n BIGINT, ALGORITHM=INPLACE")
    fails("ALTER TABLE scratch DROP PRIMARY KEY, ALGORITHM=INPLACE")


def test_not_null_without_default_behaves_as_stated(scratch):
    run("ALTER TABLE scratch ADD COLUMN ref VARCHAR(255) NOT NULL")
    assert run("SELECT ref FROM scratch")[0]["ref"] == ""
    assert "STRICT" in run("SELECT @@sql_mode AS m")[0]["m"]
    fails("INSERT INTO scratch (id) VALUES (2)")
    fails("ALTER TABLE scratch ADD COLUMN at DATETIME NOT NULL")


def test_not_null_on_a_column_with_nulls_fails(scratch):
    fails("ALTER TABLE scratch MODIFY n INT NOT NULL")


def test_foreign_keys_block_what_the_map_says_they_block():
    fails("ALTER TABLE orders DROP COLUMN customer_id")
    fails("ALTER TABLE orders DROP INDEX ix_customer")
    fails("DROP TABLE orders")
    fails("TRUNCATE TABLE orders")


def test_column_in_a_check_or_generated_column_is_refused(scratch):
    run("ALTER TABLE scratch ADD COLUMN m INT, ADD CONSTRAINT ck_nm CHECK (n < m)")
    fails("ALTER TABLE scratch DROP COLUMN n")
    run("ALTER TABLE scratch DROP CHECK ck_nm, ADD COLUMN g INT AS (m + 1)")
    fails("ALTER TABLE scratch DROP COLUMN m")


def test_views_break_without_a_warning(scratch):
    run("CREATE VIEW scratch_view AS SELECT v FROM scratch")
    try:
        run("ALTER TABLE scratch DROP COLUMN v")
        fails("SELECT * FROM scratch_view")
    finally:
        run("DROP VIEW scratch_view")


# -- cases the map must not overstate or understate ----------------------------

@pytest.mark.parametrize("sql", ["DELETE FROM v_orders WHERE id = 1", "UPDATE v_orders SET note = 'y' WHERE id = 1"])
def test_a_row_change_through_a_view_is_reported_as_not_followed(sql):
    result = mapped(sql)
    assert result["status"] == "partial" and "view_target" in {gap["area"] for gap in result["gaps"]}
    assert not statuses(result, "triggers", "mdv_map.v_orders")


def test_dropping_an_indexed_column_is_refused_instant(scratch):
    assert "Drop column v: INPLACE, rebuild" in titles(mapped("ALTER TABLE scratch DROP COLUMN v"))
    fails("ALTER TABLE scratch DROP COLUMN v, ALGORITHM=INSTANT")
    run("ALTER TABLE scratch DROP COLUMN v, ALGORITHM=INPLACE")


def test_one_alter_runs_with_one_algorithm(scratch):
    sql = "ALTER TABLE scratch ADD COLUMN a INT, ADD INDEX ia (a)"
    execution = [title for title in titles(mapped(sql)) if ": " in title]
    assert execution and all(title.endswith("DEPENDS") for title in execution), execution
    fails(sql + ", ALGORITHM=INSTANT")


def test_tables_dropped_together_do_not_block_each_other():
    run("CREATE TABLE par (id INT PRIMARY KEY)")
    run("CREATE TABLE kid (id INT PRIMARY KEY, p INT, CONSTRAINT fk_kid FOREIGN KEY (p) REFERENCES par (id))")
    try:
        assert not any("references this table" in title for title in titles(mapped("DROP TABLE par, kid")))
        run("ALTER TABLE kid DROP FOREIGN KEY fk_kid, DROP COLUMN p")
        run("DROP TABLE par, kid")
    finally:
        run("DROP TABLE IF EXISTS kid, par")


# -- the map never contradicts the server about a type change -------------------

TYPE_CHANGES = [
    ("VARBINARY(10)", "VARBINARY(20)"), ("VARBINARY(200)", "VARBINARY(255)"), ("VARBINARY(255)", "VARBINARY(256)"),
    ("VARBINARY(20)", "VARBINARY(10)"), ("VARCHAR(10)", "VARCHAR(20)"), ("VARCHAR(63)", "VARCHAR(64)"),
    ("VARCHAR(64)", "VARCHAR(100)"), ("VARCHAR(20)", "VARCHAR(10)"),
    ("VARCHAR(255) CHARACTER SET latin1", "VARCHAR(256)"), ("BINARY(10)", "BINARY(20)"), ("CHAR(10)", "CHAR(20)"),
    ("DECIMAL(10,0)", "DECIMAL(10)"), ("DOUBLE", "DOUBLE PRECISION"), ("DOUBLE", "REAL"),
    ("DECIMAL(10,2)", "DECIMAL(12,2)"), ("DATETIME", "DATETIME(6)"), ("DATETIME", "DATETIME(0)"),
    ("INT", "INT(11)"), ("INT", "BIGINT"), ("INT", "INT UNSIGNED"), ("TINYINT(1)", "BOOLEAN"), ("FLOAT", "FLOAT(24)"),
    ("TEXT", "LONGTEXT"), ("VARCHAR(10)", "VARCHAR(20) NOT NULL"), ("VARCHAR(10)", "VARCHAR(20) FIRST"),
    ("INT", "INT SIGNED"), ("INT UNSIGNED", "INT UNSIGNED COLUMN_FORMAT DYNAMIC"), ("INT", "INT STORAGE DISK"),
    ("INT(10) UNSIGNED ZEROFILL", "INT ZEROFILL"), ("MEDIUMTEXT", "TEXT(70000)"), ("MEDIUMBLOB", "BLOB(70000)"),
    ("VARCHAR(10)", "VARCHAR(20) CHARACTER SET latin1 FIRST"), ("VARBINARY(255)", "VARBINARY(256) FIRST"),
    ("ENUM('a','b')", "ENUM('b') FIRST"), ("VARCHAR(10) COLLATE utf8mb4_bin", "VARCHAR(20) FIRST"),
    ("INT", "BIGINT FIRST"), ("INT", "INT FIRST"),
]


@pytest.mark.parametrize("old, new", TYPE_CHANGES)
def test_type_change_verdict_matches_the_server(old, new):
    run("CREATE TABLE typed (id INT PRIMARY KEY, c " + old + ")")
    try:
        accepted = {}
        for algorithm_name in ("INSTANT", "INPLACE"):
            run("CREATE TABLE typed_copy LIKE typed")
            try:
                run(f"ALTER TABLE typed_copy MODIFY c {new}, ALGORITHM={algorithm_name}")
                accepted[algorithm_name] = True
            except pymysql.err.MySQLError:
                accepted[algorithm_name] = False
            run("DROP TABLE typed_copy")
        verdict = next(t for t in titles(mapped(f"ALTER TABLE typed MODIFY c {new}")) if t.startswith("Modify column c"))
        if verdict.endswith(": COPY"):
            assert not accepted["INPLACE"] and not accepted["INSTANT"], (verdict, accepted)
        elif "INPLACE" in verdict:
            assert accepted["INPLACE"], (verdict, accepted)
        elif verdict.endswith(": INSTANT"):
            assert accepted["INSTANT"], (verdict, accepted)
    finally:
        run("DROP TABLE IF EXISTS typed_copy, typed")


# -- statements the review cannot read, and names that are not tables -----------

UNREAD = [
    ("ALTER TABLE mo DROP COLUMN b, ADD INDEX ix_a (a)", ["drop_column", "add_index"]),
    ("ALTER TABLE mo ADD INDEX ix_a (a), ADD INDEX ix_b (b)", ["add_index", "add_index"]),
    ("ALTER TABLE mo DROP INDEX ix_old, ADD COLUMN c INT", ["drop_index", "add_column"]),
    ("ALTER TABLE mo DROP FOREIGN KEY fk_mo, DROP COLUMN p", ["drop_foreign_key", "drop_column"]),
    ("ALTER TABLE mo DROP INDEX ix_old", ["drop_index"]),
    ("DROP INDEX ix_old ON mo", ["drop_index"]),
    ("ALTER TABLE mo DROP FOREIGN KEY fk_mo", ["drop_foreign_key"]),
]


@pytest.mark.parametrize("sql, kinds", UNREAD)
def test_dropped_names_and_multiple_changes_on_a_real_server(sql, kinds):
    run("CREATE TABLE mo_parent (id INT PRIMARY KEY)")
    run("CREATE TABLE mo (id INT PRIMARY KEY, a INT, b INT, p INT, KEY ix_old (a), "
        "CONSTRAINT fk_mo FOREIGN KEY (p) REFERENCES mo_parent (id))")
    try:
        facts = parse_sql(sql)[0]
        assert facts.tables == ([] if facts.analysis_status == "unreadable" else ["mo"])
        result = mapped(sql)
        assert [change["kind"] for change in result["changes"]] == kinds
        tables = {node["label"].split(".")[-1] for node in result["nodes"] if node["kind"] == "table"}
        assert tables <= {"mo", "mo_parent"}, tables
        run(sql)  # the server accepts what the map read
    finally:
        run("DROP TABLE IF EXISTS mo, mo_parent")


def test_the_foreign_key_named_like_its_index_still_blocks_dropping_it():
    run("CREATE TABLE same_parent (id INT PRIMARY KEY)")
    run("CREATE TABLE same_child (id INT PRIMARY KEY, p INT, CONSTRAINT fk_same FOREIGN KEY (p) "
        "REFERENCES same_parent (id))")
    try:
        result = mapped("ALTER TABLE same_child DROP INDEX fk_same")
        assert "Foreign key fk_same may rely on index fk_same" in titles(result), titles(result)
        with pytest.raises(pymysql.err.MySQLError) as refused:
            run("ALTER TABLE same_child DROP INDEX fk_same")
        assert refused.value.args[0] == 1553
    finally:
        run("DROP TABLE IF EXISTS same_child, same_parent")
