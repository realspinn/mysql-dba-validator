"""The Change Consequence Map: what one analysed statement could affect, and on what
evidence.

Pure assembly from the statement's operations and, when the operator asked for it, a
read-only inspection (backend.dependencies). Deterministic. It never feeds a score,
confidence or validation result.

Two things are kept apart on every consequence:
- relationship: whether the link between the change and the object is "confirmed"
  (MySQL metadata returned it), "possible" (a name match, or an unconfirmed target), or
  "statement" (it is what the SQL itself says);
- effect: whether what follows is "documented" MySQL behaviour, "possible" (depends on
  data, code or settings that were not read), or "observed" (seen at the time shown).
"""

from __future__ import annotations

from dataclasses import replace

from .change_operations import Change, Operation, describe_change, read_unreadable
from .dependencies import (
    CONFIRMED,
    INCOMPLETE,
    NOT_FOUND,
    NOT_INSPECTED,
    Inspection,
    Table,
    inspect,
    now,
)
from . import ddl_rules
from .parser import ANALYSED, UNREADABLE, StatementFacts

MAP_VERSION = 1

_ROW_KINDS = frozenset({"delete_rows", "update_rows", "insert_rows"})
_KIND_LABELS = {
    "add_column": "Add column", "drop_column": "Drop column", "modify_column": "Modify column",
    "rename_column": "Rename column", "set_default": "Change column default", "add_index": "Add index",
    "add_unique_index": "Add unique index", "add_fulltext_index": "Add FULLTEXT index",
    "add_spatial_index": "Add SPATIAL index", "drop_index": "Drop index", "rename_index": "Rename index",
    "add_primary_key": "Add primary key", "drop_primary_key": "Drop primary key",
    "add_foreign_key": "Add foreign key", "drop_foreign_key": "Drop foreign key",
    "add_check": "Add check constraint", "drop_constraint": "Drop constraint", "rename_table": "Rename table",
    "drop_table": "Drop table", "drop_view": "Drop view", "truncate_table": "Truncate table",
    "create_object": "Create object", "delete_rows": "Delete rows", "update_rows": "Update rows",
    "insert_rows": "Insert rows", "unsupported_clause": "Clause not assessed",
}
# Why a missing piece matters, by the area of the check that reports it.
_WHY = {
    "server": "Version-specific behaviour and dependencies could not be checked.",
    "privileges": "An object the login cannot see looks the same as no object.",
    "table": "Nothing about this table's relationships could be established.",
    "columns": "Effects that depend on the column definitions may be missing.",
    "indexes": "Index effects may be missing.",
    "foreign_keys_referencing": "A referencing table can block the change or be changed by it.",
    "foreign_keys_declared": "A parent table constraint can reject the change.",
    "views": "A view that uses the table can stop working.",
    "view_definitions": "Whether the view depends on the column is unknown.",
    "triggers": "A trigger can change other data, or fail after a column change.",
    "other_triggers": "A trigger on another table can use this table.",
    "routines": "A stored routine can depend on the table without any metadata saying so.",
    "events": "A scheduled event can depend on the table.",
    "check_constraints": "A check constraint can block a column change.",
    "workload": "Current or past use of the table was not seen.",
    "metadata_locks": "Open transactions can make the change wait, and queue statements behind it.",
    "index_usage": "How much the table and its indexes are used is not fully known.",
    "lock_waits": "Current contention on the table is not fully known.",
    "statement_history": "Which statements use the table is not fully known.",
    "traversal": "Relationships beyond the limit were not followed.",
    "inspection": "Part of the inspection did not run.",
}
_NEXT = {
    "privileges": "Review with a login that holds the privileges named in each gap, or check by hand.",
    "triggers": "Ask for the TRIGGER privilege on the table, or run SHOW TRIGGERS as an account that has it.",
    "views": "Have an account with global SELECT and SHOW VIEW privileges list the views that use the table.",
    "foreign_keys_referencing": "Have an account with a global SELECT privilege list referencing foreign keys.",
    "routines": "Search routine source and application code for the table name.",
    "events": "Review scheduled events for the table name.",
    "workload": "Request lock and workload observations, or review them in your monitoring.",
    "metadata_locks": "Look for open transactions on the table just before the change window.",
}


class _Map:
    def __init__(self, series: str | None, patch: int | None, collected_at: str | None):
        self.series, self.patch, self.collected_at = series, patch, collected_at
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self.evidence: dict[str, dict] = {}
        self.consequences: list[dict] = []
        self.gaps: list[dict] = []
        # Foreign keys (by position) that the statement itself removes.
        self.gone_fks: set[int] = set()
        # (table, name) of what the statement drops. Indexes and constraints are separate
        # namespaces: InnoDB often gives a foreign key and its index the same name.
        self.dropped_indexes: set[tuple[str, str]] = set()
        self.dropped_foreign_keys: set[tuple[str, str]] = set()
        self.dropped_constraints: set[tuple[str, str]] = set()

    def node(self, node_id: str, kind: str, label: str, **extra) -> str:
        self.nodes.setdefault(node_id, {"id": node_id, "kind": kind, "label": label, **extra})
        return node_id

    def edge(self, source: str, target: str, relation: str, certainty: str, evidence: list[str],
             kind: str) -> None:
        edge = {"from": source, "to": target, "relation": relation, "certainty": certainty, "evidence": evidence,
                "type": kind}
        if edge not in self.edges:
            self.edges.append(edge)

    def _evidence(self, key: str, **fields) -> str:
        for existing in self.evidence.values():
            if existing["key"] == key:
                return existing["id"]
        identifier = f"E{len(self.evidence) + 1}"
        self.evidence[identifier] = {"id": identifier, "key": key, **fields}
        return identifier

    def sql_evidence(self) -> str:
        return self._evidence("sql", kind="sql_text", source="The submitted statement", object=None,
                              detail="Read from the SQL text. The statement was not executed.",
                              collected_at=None, currency="submitted", url=None, limitations=None)

    def metadata(self, source: str, target: str, detail: str, limitations: str | None = None) -> str:
        return self._evidence(f"{source}|{target}|{detail}", kind="database_metadata", source=source,
                              object=target, detail=detail, collected_at=self.collected_at, currency="current",
                              url=None, limitations=limitations)

    def observation(self, source: str, target: str, detail: str, currency: str, limitations: str) -> str:
        return self._evidence(f"{source}|{target}|{detail}", kind="observation", source=source, object=target,
                              detail=detail, collected_at=self.collected_at, currency=currency, url=None,
                              limitations=limitations)

    def manual(self, page: str, detail: str) -> str:
        series = self.series or "8.4"
        return self._evidence(f"doc|{page}|{detail}", kind="documentation", object=None, detail=detail,
                              source=f"MySQL {series} Reference Manual", collected_at=None,
                              currency="documentation", url=ddl_rules.MANUAL.format(series=series) + page,
                              limitations=(None if self.series else
                                           "The server version was not confirmed; MySQL 8.4 is linked."))

    def add(self, title: str, detail: str, *, relationship: str, effect: str, objects: list[str],
            evidence: list[str], conditions: list[str] | None = None, verify: str | None = None,
            category: str = "dependency", impact: str | None = None) -> None:
        if any(item["title"] == title and item["objects"] == objects for item in self.consequences):
            return
        self.consequences.append({
            "id": f"C{len(self.consequences) + 1}", "category": category, "title": title, "detail": detail,
            "relationship": relationship, "effect": effect, "objects": objects, "evidence": evidence,
            "conditions": conditions or [], "verify": verify, "impact": impact,
        })

    def gap(self, area: str, status: str, reason: str, table: str | None = None, why: str | None = None,
            next_step: str | None = None) -> None:
        entry = {"area": area, "table": table, "status": status, "reason": reason,
                 "why": why or _WHY.get(area, "The map is incomplete here."),
                 "next": next_step or _NEXT.get(area)}
        if entry not in self.gaps:
            self.gaps.append(entry)


def _words(*columns: str) -> str:
    return ", ".join(columns)


def _label(operation: Operation) -> str:
    label = _KIND_LABELS.get(operation.kind, operation.kind)
    if operation.name and operation.columns and operation.kind.startswith("add_"):
        return f"{label} {operation.name} ({_words(*operation.columns)})"
    if operation.columns:
        label += " " + _words(*operation.columns)
    if operation.name:
        label += (" to " if operation.kind in ("rename_column", "rename_table", "modify_column") else " ") \
            + operation.name
    return label


def _table_node(m: _Map, key: str, table: Table | None) -> str:
    found = None if table is None else table.status == CONFIRMED
    return m.node(f"table:{key}", "view" if table and table.info.get("TABLE_TYPE") == "VIEW" else "table",
                  key, found=found)


def _column(table: Table | None, name: str) -> dict | None:
    if table is None:
        return None
    return next((c for c in table.columns if str(c.get("COLUMN_NAME", "")).lower() == name.lower()), None)


# -- schema changes ------------------------------------------------------------

def _algorithm(m: _Map, operation: Operation, node: str, table: Table | None, *, combined: bool = False,
               alter: bool = False, replaces_key: bool = False) -> None:
    info = table.info if table else {}
    engine = str(info.get("ENGINE") or "")
    if engine and engine.upper() != "INNODB":
        m.gap("ddl_behaviour", "unsupported", f"The table uses {engine}; documented online DDL behaviour here "
              "covers InnoDB only.", table.key, "How the change locks and rebuilds the table is not established.")
        return
    column = _column(table, operation.columns[0]) if operation.columns else None
    series = m.series or "8.4"
    result = ddl_rules.algorithm(operation, series=series, patch=m.patch, table_info=info, column=column,
                                 indexes=table.indexes if table else None)
    if result is None:
        if alter:
            m.gap("ddl_behaviour", "unsupported", f"No documented online DDL behaviour is listed here for: "
                  f"{_label(operation)}.", table.key if table else None,
                  "How this part locks or rebuilds the table is not established.")
        return
    kind, conditions = result
    conditions = list(conditions)
    if operation.kind == "drop_primary_key" and replaces_key:
        kind, conditions = ddl_rules.INPLACE_REBUILD, ["The same statement adds a primary key in its place."]
    # MySQL runs one ALTER with one algorithm, so a clause's own entry can understate it.
    if combined and kind not in (ddl_rules.COPY, ddl_rules.DEPENDS):
        alone = "INPLACE with a table rebuild" if kind == ddl_rules.INPLACE_REBUILD else kind.upper()
        conditions.insert(0, f"On its own this change is documented as {alone}. This ALTER makes several changes, "
                             "which run with one algorithm that all of them must allow, so that may not apply.")
        kind = ddl_rules.DEPENDS
    if m.series is None:
        conditions.append("The server version and storage engine were not confirmed. This is the InnoDB "
                          "behaviour documented for MySQL 8.4; older 8.0 releases differ for some operations.")
    elif not engine:
        conditions.append("The storage engine was not read; this is the InnoDB behaviour.")
    if kind in (ddl_rules.INSTANT, ddl_rules.INPLACE, ddl_rules.INPLACE_REBUILD):
        conditions.append("A brief exclusive metadata lock is still needed.")
    evidence = [m.sql_evidence(), m.manual(ddl_rules.ONLINE_DDL, "Online DDL operations")]
    if column is not None and operation.kind == "modify_column":
        evidence.append(m.metadata("information_schema.COLUMNS", table.key,
                                   f"Current definition of {column['COLUMN_NAME']}: {column.get('COLUMN_TYPE')}, "
                                   f"nullable {column.get('IS_NULLABLE')}."))
    m.add(f"{_label(operation)}: {'INPLACE, rebuild' if kind == ddl_rules.INPLACE_REBUILD else kind.upper()}",
          ddl_rules.SUMMARY[kind], relationship="statement",
          effect="documented" if m.series and kind != ddl_rules.DEPENDS else "possible", objects=[node],
          evidence=evidence, conditions=conditions, category="execution",
          verify="Run the same change on a copy of the table with ALGORITHM= and LOCK= stated, so MySQL refuses "
                 "it rather than falling back.")


def _metadata_lock(m: _Map, node: str, key: str, related: list[str]) -> None:
    detail = ("The change needs an exclusive metadata lock on the table. It waits for transactions that have "
              "used the table to end, and while it waits, later statements on the table queue behind it.")
    conditions = ([f"MySQL extends metadata locks to tables related by a foreign key: {_words(*related)}."]
                  if related else [])
    m.add(f"Metadata lock on {key}", detail, relationship="statement", effect="documented", objects=[node],
          evidence=[m.manual(ddl_rules.METADATA_LOCKING, "Metadata locking")], conditions=conditions,
          verify="Check for long-running and idle-in-transaction sessions before the change window.",
          category="execution")


def _text_matches(m: _Map, inspection: Inspection, key: str, node: str, effect_text: str) -> None:
    for match in inspection.text_matches:
        if match["table"] != key:
            continue
        other = m.node(f"{match['kind']}:{match['name']}", match["kind"], match["name"])
        evidence = m.metadata(f"information_schema ({match['kind']} definitions)", key,
                              f"{match['name']} names {key.split('.')[-1]} in its definition.",
                              "A text match only: the name may be a comment, a string or another object.")
        m.edge(node, other, "is named in", "possible", [evidence], "name_match")
        m.add(f"{match['kind'].capitalize()} {match['name']} names this table", effect_text,
              relationship="possible", effect="possible", objects=[node, other], evidence=[evidence],
              verify=f"Read the definition of {match['name']}.", impact="breaks")


def _views_of(m: _Map, inspection: Inspection, key: str, node: str) -> list[tuple[dict, str, str]]:
    """Add every view below the table to the graph; return (entry, node, evidence)."""
    out, known = [], {key: node}
    for entry in sorted(inspection.views, key=lambda item: item["depth"]):
        parent = known.get(entry["uses"])
        if parent is None:
            continue
        view = m.node(f"view:{entry['view']}", "view", entry["view"])
        known[entry["view"]] = view
        evidence = m.metadata("information_schema.VIEW_TABLE_USAGE", entry["uses"],
                              f"View {entry['view']} uses {entry['uses']}.")
        m.edge(parent, view, "is used by view", "confirmed", [evidence], "view")
        out.append((entry, view, evidence))
    return out


def _fk_edges(m: _Map, inspection: Inspection) -> dict[int, str]:
    evidence_ids = {}
    for index, fk in enumerate(inspection.foreign_keys):
        parent = _table_node(m, fk["parent"], inspection.tables.get(fk["parent"]))
        child = _table_node(m, fk["child"], inspection.tables.get(fk["child"]))
        evidence = m.metadata("information_schema.KEY_COLUMN_USAGE, REFERENTIAL_CONSTRAINTS", fk["child"],
                              f"{fk['name']}: {fk['child']} ({_words(*fk['columns'])}) references {fk['parent']} "
                              f"({_words(*fk['parent_columns'])}), ON DELETE {fk['on_delete']}, ON UPDATE "
                              f"{fk['on_update']}.")
        m.edge(child, parent, f"references (foreign key {fk['name']})", "confirmed", [evidence], "foreign_key")
        evidence_ids[index] = evidence
    return evidence_ids


def _using(columns: list[str], column: str) -> bool:
    return column.lower() in (name.lower() for name in columns)


def _column_consequences(m: _Map, inspection: Inspection, table: Table, node: str, operation: Operation,
                         fk_evidence: dict[int, str]) -> None:
    """Objects that depend on a column being dropped, renamed or modified."""
    column = operation.columns[0]
    verb = {"drop_column": "Dropping", "rename_column": "Renaming", "modify_column": "Modifying"}[operation.kind]
    renaming = operation.kind == "rename_column" or (operation.kind == "modify_column" and operation.name)
    breaks = operation.kind == "drop_column" or renaming

    for index, fk in enumerate(inspection.foreign_keys):
        child_side = fk["child"] == table.key and _using(fk["columns"], column)
        parent_side = fk["parent"] == table.key and _using(fk["parent_columns"], column)
        if not (child_side or parent_side) or (index in m.gone_fks and operation.kind == "drop_column"):
            continue
        objects = [node, f"table:{fk['parent'] if child_side else fk['child']}"]
        if operation.kind == "drop_column":
            title = f"{column} is part of foreign key {fk['name']}"
            detail = "MySQL is expected to reject dropping a column that a foreign key uses."
            effect = "possible"
        elif operation.kind == "modify_column":
            title = f"{column} is part of foreign key {fk['name']}"
            detail = ("Both sides of a foreign key must keep compatible types; MySQL can reject the change.")
            effect = "possible"
        else:
            title = f"Foreign key {fk['name']} follows the new column name"
            detail = "MySQL updates foreign key definitions when a column is renamed."
            effect = "documented"
        m.add(title, detail, relationship="confirmed", effect=effect, objects=objects,
              evidence=[fk_evidence[index], m.manual(ddl_rules.ALTER_TABLE, "ALTER TABLE and foreign keys")], impact="blocks" if effect == "possible" else None)

    for name, index in table.indexes.items():
        if not _using(index["columns"], column) or operation.kind != "drop_column" \
                or (table.key, name.lower()) in m.dropped_indexes \
                or (index["unique"] and (table.key, name.lower()) in m.dropped_constraints):
            continue
        only = len(index["columns"]) == 1
        evidence = m.metadata("information_schema.STATISTICS", table.key,
                              f"Index {name} ({_words(*index['columns'])}).")
        other = m.node(f"index:{table.key}.{name}", "index", name)
        m.edge(node, other, "has index", "confirmed", [evidence], "index")
        detail = ("The index is dropped with its only column." if only else
                  "The column is removed from the index, which changes what the index can serve.")
        if index["unique"] and not only:
            detail += " A unique index then enforces uniqueness on fewer columns and can reject the change."
        m.add(f"Index {name} contains {column}", detail, relationship="confirmed", effect="documented",
              objects=[node, other], evidence=[evidence, m.manual(ddl_rules.ALTER_TABLE, "Dropping columns")])

    for other_column in table.columns:
        expression = str(other_column.get("GENERATION_EXPRESSION") or "").lower()
        if breaks and f"`{column.lower()}`" in expression:
            evidence = m.metadata("information_schema.COLUMNS", table.key,
                                  f"Generated column {other_column['COLUMN_NAME']} uses {column}.")
            m.add(f"Generated column {other_column['COLUMN_NAME']} uses {column}",
                  "Generated column expressions are not rewritten; MySQL can reject the change.",
                  relationship="confirmed", effect="possible", objects=[node], evidence=[evidence], impact="blocks")

    for constraint in inspection.check_constraints:
        if constraint["table"] == table.key and (table.key, constraint["name"].lower()) not in m.dropped_constraints:
            evidence = m.metadata("information_schema.CHECK_CONSTRAINTS", table.key,
                                  f"Check constraint {constraint['name']} names an affected column.")
            m.add(f"Check constraint {constraint['name']} names an affected column",
                  "MySQL can reject a column change that a check constraint uses.", relationship="possible",
                  effect="possible", objects=[node], evidence=[evidence], impact="blocks")

    for entry, view, evidence in _views_of(m, inspection, table.key, node):
        mentions = entry["column_mentions"].get(column)
        if entry["depth"] != 1 or mentions is False or not breaks:
            continue
        detail = ("The view definition names the column. MySQL gives no warning; the view is expected to fail "
                  "when it is next used." if mentions else
                  "The view uses this table. Whether it uses the column could not be checked.")
        m.add(f"{verb} {column} can break view {entry['view']}", detail, relationship="confirmed",
              effect="possible", objects=[node, view],
              evidence=[evidence, m.manual(ddl_rules.VIEWS, "Views and dropped or renamed columns")],
              verify=f"SHOW CREATE VIEW {entry['view']}; CHECK TABLE {entry['view']} after the change.", impact="breaks")

    for trigger in inspection.triggers:
        if trigger["table"] == table.key and trigger["mentions_column"] and breaks:
            other = f"trigger:{trigger['name']}"
            m.add(f"Trigger {trigger['name']} names {column}",
                  "A trigger body is not rewritten. If it uses this column, it fails when it next fires, and the "
                  "statement that fired it fails with it.", relationship="possible", effect="possible",
                  objects=[node, other],
                  evidence=[m.metadata("information_schema.TRIGGERS", table.key,
                                       f"Trigger {trigger['name']} names an affected column.",
                                       "A name match; with several columns it does not say which.")],
                  verify=f"Read the body of trigger {trigger['name']}.", impact="breaks")


def _schema_operation(m: _Map, inspection: Inspection | None, table: Table | None, node: str,
                      operation: Operation, fk_evidence: dict[int, str], *, combined: bool = False,
                      alter: bool = False, replaces_key: bool = False) -> None:
    kind = operation.kind
    details = operation.details
    _algorithm(m, operation, node, table, combined=combined, alter=alter, replaces_key=replaces_key)

    if kind == "add_column":
        column = operation.columns[0]
        if _column(table, column) is not None:
            m.add(f"A column named {column} already exists", "The statement is expected to fail.",
                  relationship="confirmed", effect="documented", objects=[node],
                  evidence=[m.metadata("information_schema.COLUMNS", table.key, f"{column} is a current column.")], impact="blocks")
        if details.get("not_null") and not details.get("has_default") and not details.get("auto_increment") \
                and not details.get("generated"):
            m.add(f"Existing rows get an implicit value for {column}",
                  "NOT NULL without DEFAULT: MySQL fills existing rows with the data type's implicit default "
                  "(an empty string or zero). In strict mode, a later INSERT that leaves the column out fails.",
                  relationship="statement", effect="documented", objects=[node],
                  evidence=[m.sql_evidence(), m.manual("data-type-defaults.html", "Implicit default handling")],
                  conditions=["Some types have no usable implicit default: a date or time column can be refused "
                              "on a table that has rows, depending on sql_mode.",
                              "sql_mode of the session that runs the statement is not known here."],
                  verify="Find INSERT statements in the application and in stored code that omit this column.",
                  category="data", impact="data")
            if inspection is not None and table is not None:
                _text_matches(m, inspection, table.key, node,
                              "If it inserts into this table without the new column, those inserts fail in "
                              "strict mode after the change.")
    elif kind in ("drop_column", "rename_column", "modify_column"):
        column = operation.columns[0]
        if table is not None and table.columns and _column(table, column) is None:
            m.add(f"No column named {column} was found", "The statement is expected to fail, or the map is "
                  "reading a different schema.", relationship="confirmed", effect="possible", objects=[node],
                  evidence=[m.metadata("information_schema.COLUMNS", table.key, f"{column} is not listed.")], impact="blocks")
        if kind == "modify_column" and details.get("not_null"):
            m.add(f"{column} must not contain NULL",
                  "Making the column NOT NULL fails in strict mode if any row holds NULL.",
                  relationship="statement", effect="possible", objects=[node],
                  evidence=[m.sql_evidence(), m.manual(ddl_rules.ONLINE_DDL, "Making a column NOT NULL")],
                  verify="Count NULL values in the column before the change.", category="data", impact="blocks")
        if inspection is not None and table is not None:
            _column_consequences(m, inspection, table, node, operation, fk_evidence)
            if kind != "modify_column" or operation.name:
                _text_matches(m, inspection, table.key, node,
                              "If it uses the column, it fails when it next runs.")
    elif kind in ("drop_table", "rename_table", "drop_view"):
        verb = "Renaming" if kind == "rename_table" else "Dropping"
        if inspection is None or table is None:
            return
        for entry, view, evidence in _views_of(m, inspection, table.key, node):
            m.add(f"{verb} {table.name} breaks view {entry['view']}" if entry["depth"] == 1 else
                  f"View {entry['view']} depends on an affected view",
                  "MySQL gives no warning; the view returns an error when it is next used.",
                  relationship="confirmed", effect="documented", objects=[node, view],
                  evidence=[evidence, m.manual(ddl_rules.VIEWS, "Views whose base table is gone")], impact="breaks")
        _text_matches(m, inspection, table.key, node, "If it uses the table, it fails when it next runs.")
        if kind == "drop_table":
            for trigger in inspection.triggers:
                if trigger["table"] == table.key:
                    m.add(f"Trigger {trigger['name']} is dropped with the table",
                          "Triggers are dropped together with their table.", relationship="confirmed",
                          effect="documented", objects=[node, f"trigger:{trigger['name']}"],
                          evidence=[m.manual("drop-table.html", "DROP TABLE drops triggers")])
        for index, fk in enumerate(inspection.foreign_keys):
            if fk["parent"] != table.key or fk["child"] == table.key or (kind == "drop_table"
                                                                        and index in m.gone_fks):
                continue
            if kind == "drop_table":
                title, detail = (f"{fk['child']} references this table",
                                 "With foreign_key_checks enabled, MySQL rejects dropping a referenced table.")
            elif kind == "rename_table":
                title, detail = (f"Foreign key {fk['name']} follows the new name",
                                 "MySQL updates foreign key references when a table is renamed.")
            else:
                continue
            m.add(title, detail, relationship="confirmed", effect="documented",
                  impact="blocks" if kind == "drop_table" else None, objects=[node, f"table:{fk['child']}"],
                  evidence=[fk_evidence[index], m.manual(ddl_rules.FOREIGN_KEYS, "Referenced tables")],
                  conditions=["foreign_key_checks of the session that runs the statement is not known here."]
                  if kind == "drop_table" else None)
    elif kind == "truncate_table":
        m.add("TRUNCATE removes every row without firing triggers",
              "DELETE triggers do not fire, and the AUTO_INCREMENT counter is reset.", relationship="statement",
              effect="documented", objects=[node],
              evidence=[m.manual("truncate-table.html", "TRUNCATE TABLE")], category="data", impact="data")
        for index, fk in enumerate(inspection.foreign_keys if inspection and table else []):
            if fk["parent"] == table.key and fk["child"] != table.key:
                m.add(f"{fk['child']} references this table",
                      "MySQL rejects TRUNCATE on a table that another table's foreign key references.",
                      relationship="confirmed", effect="documented", objects=[node, f"table:{fk['child']}"],
                      evidence=[fk_evidence[index], m.manual("truncate-table.html", "TRUNCATE TABLE")],
                      conditions=["Applies while foreign_key_checks is enabled."], impact="blocks")
    elif kind in ("drop_index", "drop_primary_key") and table is not None and inspection is not None:
        name = "PRIMARY" if kind == "drop_primary_key" else operation.name
        index = next((value for key, value in table.indexes.items() if key.lower() == name.lower()), None)
        if index is None:
            if table.indexes:
                m.add(f"No index named {name} was found", "The statement is expected to fail.",
                      relationship="confirmed", effect="possible", objects=[node],
                      evidence=[m.metadata("information_schema.STATISTICS", table.key, f"{name} is not listed.")], impact="blocks")
            return
        other = m.node(f"index:{table.key}.{name}", "index", name)
        evidence = m.metadata("information_schema.STATISTICS", table.key,
                              f"Index {name} ({_words(*index['columns'])}).")
        m.edge(node, other, "has index", "confirmed", [evidence], "index")
        first = [column.lower() for column in index["columns"]]
        for position, fk in enumerate(inspection.foreign_keys):
            columns = fk["columns"] if fk["child"] == table.key else \
                fk["parent_columns"] if fk["parent"] == table.key else None
            if position not in m.gone_fks and columns \
                    and first[:len(columns)] == [column.lower() for column in columns]:
                m.add(f"Foreign key {fk['name']} may rely on index {name}",
                      "MySQL rejects dropping the index if no other index can support the foreign key.",
                      relationship="confirmed", effect="possible", objects=[other, node],
                      evidence=[evidence, fk_evidence[position]], impact="blocks")
        m.add(f"Queries that use {name} lose it",
              "Statements that used this index need another index or scan more rows. Which statements use it "
              "was not established.", relationship="confirmed", effect="possible", objects=[node, other],
              evidence=[evidence], verify="Check index usage in monitoring over a full business cycle.",
              category="performance", impact="breaks")
    elif kind == "drop_constraint":
        name = (operation.name or "").lower()
        if any(fk["child"] == (table.key if table else None) and fk["name"].lower() == name
               for fk in (inspection.foreign_keys if inspection else [])):
            what = "It is a foreign key: its checks and referential actions stop."
        elif table is not None and any(key.lower() == name and value["unique"]
                                       for key, value in table.indexes.items()):
            what = "It is a unique key: duplicate values become possible."
        else:
            what = "Which kind of constraint it is was not established."
        m.add(f"Constraint {operation.name} is removed", f"Its rule is no longer enforced. {what}",
              relationship="statement", effect="documented", objects=[node],
              evidence=[m.sql_evidence(), m.manual(ddl_rules.ALTER_TABLE, "Dropping constraints")],
              category="data", impact="breaks")
    elif kind == "add_foreign_key":
        parent = details["parent"]
        m.add(f"Existing rows are checked against {parent.name}",
              "While foreign_key_checks is enabled, the statement fails if a row has no matching parent row. "
              "Rows were not read.", relationship="statement", effect="possible",
              objects=[node] + [n for n in m.nodes if n.startswith("table:") and n.endswith("." + parent.name)],
              evidence=[m.sql_evidence(), m.manual(ddl_rules.FOREIGN_KEYS, "Foreign key checks")],
              category="data", impact="blocks")


# -- row changes ---------------------------------------------------------------

def _row_operation(m: _Map, inspection: Inspection, table: Table, node: str, operation: Operation,
                   fk_evidence: dict[int, str]) -> None:
    event = {"delete_rows": "DELETE", "update_rows": "UPDATE", "insert_rows": "INSERT"}[operation.kind]
    certain = operation.details.get("certain", True)
    affected = [(table.key, event, {column.lower() for column in operation.columns})]
    seen = set()
    while affected:
        key, change, columns = affected.pop(0)
        state = (key, change, frozenset(columns))
        if state in seen:
            continue
        seen.add(state)
        here = f"table:{key}"
        for trigger in inspection.triggers:
            if trigger["table"] == key and trigger["event"] == change and key == table.key:
                other = m.node(f"trigger:{trigger['name']}", "trigger", trigger["name"])
                evidence = m.metadata("information_schema.TRIGGERS", key,
                                      f"{trigger['timing']} {trigger['event']} trigger {trigger['name']}.")
                m.edge(here, other, f"fires {trigger['timing']} {trigger['event']}", "confirmed", [evidence], "trigger")
                m.add(f"Trigger {trigger['name']} fires",
                      f"A {trigger['timing']} {trigger['event']} trigger runs for each affected row. What its "
                      "body changes was not established.", relationship="confirmed", effect="documented",
                      objects=[here, other], evidence=[evidence],
                      conditions=["Only if the statement affects at least one row."],
                      verify=f"Read the body of trigger {trigger['name']}.", category="data", impact="data")
        if change == "INSERT":
            continue
        for index, fk in enumerate(inspection.foreign_keys):
            if fk["parent"] != key:
                continue
            if change == "UPDATE" and not ({c.lower() for c in fk["parent_columns"]} & columns):
                continue
            action = fk["on_delete"] if change == "DELETE" else fk["on_update"]
            child = f"table:{fk['child']}"
            manual = m.manual(ddl_rules.FOREIGN_KEYS, "Referential actions")
            conditions = ["Only where referencing rows exist. Rows were not counted.",
                          "Applies while foreign_key_checks is enabled."]
            relationship = "confirmed" if certain else "possible"
            if action in ("CASCADE", "SET NULL"):
                what = ("are deleted" if change == "DELETE" and action == "CASCADE" else
                        "get the new key value" if action == "CASCADE" else "have their reference set to NULL")
                m.add(f"Rows in {fk['child']} {what}",
                      f"ON {change} {action} ({fk['name']}). Cascaded foreign key actions do not fire triggers.",
                      relationship=relationship, effect="possible", objects=[here, child],
                      evidence=[fk_evidence[index], manual,
                                m.manual(ddl_rules.TRIGGER_CASCADES, "Cascades do not activate triggers")],
                      conditions=conditions, category="data", impact="data")
                affected.append((fk["child"], "DELETE" if change == "DELETE" and action == "CASCADE" else "UPDATE",
                                 {c.lower() for c in fk["columns"]}))
            else:
                m.add(f"{fk['child']} can block the {change}",
                      f"ON {change} {action} ({fk['name']}): MySQL rejects the change to a row that is still "
                      "referenced.", relationship=relationship, effect="possible", objects=[here, child],
                      evidence=[fk_evidence[index], manual], conditions=conditions, category="data", impact="blocks")

    for index, fk in enumerate(inspection.foreign_keys):
        if fk["child"] != table.key or event == "DELETE":
            continue
        if event == "UPDATE" and not ({c.lower() for c in fk["columns"]} & {c.lower() for c in operation.columns}):
            continue
        m.add(f"New values must exist in {fk['parent']}",
              f"Foreign key {fk['name']} rejects a value with no matching parent row.",
              relationship="confirmed", effect="possible", objects=[node, f"table:{fk['parent']}"],
              evidence=[fk_evidence[index]], category="data", impact="blocks")


# -- observations --------------------------------------------------------------

def _observations(m: _Map, inspection: Inspection) -> None:
    for table in inspection.tables.values():
        node = f"table:{table.key}"
        locks = [lock for lock in inspection.metadata_locks if lock["table"] == table.key]
        if locks:
            sessions = sorted({lock["session_id"] for lock in locks if lock["session_id"] is not None})
            detail = ", ".join(sorted({f"{lock['lock_type']} {lock['status']}" for lock in locks}))
            evidence = m.observation("performance_schema.metadata_locks", table.key,
                                     f"{len(locks)} locks by other sessions: {detail}.", "snapshot",
                                     "True only at the moment it was read.")
            m.add(f"Other sessions held metadata locks on {table.key}",
                  f"At the time read, connection IDs {_words(*map(str, sessions)) or 'unknown'} held or waited "
                  "for metadata locks. A change started then would wait for them. This does not predict what "
                  "will be running later.", relationship="confirmed", effect="observed", objects=[node],
                  evidence=[evidence], category="workload")
        waits = [wait for wait in inspection.lock_waits
                 if table.schema == inspection.database and wait["table"].lower() == table.name.lower()]
        if waits:
            evidence = m.observation("performance_schema.data_lock_waits", table.key,
                                     f"{len(waits)} InnoDB lock waits.", "snapshot",
                                     "True only at the moment it was read.")
            m.add(f"Lock waits on {table.key} at the time read",
                  "Transactions were already waiting on row or table locks here. This is current contention, "
                  "not a forecast.", relationship="confirmed", effect="observed", objects=[node],
                  evidence=[evidence], category="workload")
        counters = [row for row in inspection.index_io if row["table"] == table.key]
        if counters:
            busy = "; ".join(f"{row['index'] or 'no index'}: {row['reads']:,} reads, {row['writes']:,} writes"
                             for row in counters[:10])
            since = (f" The server has been up for {inspection.uptime_seconds:,} seconds."
                     if inspection.uptime_seconds is not None else "")
            evidence = m.observation("performance_schema.table_io_waits_summary_by_index_usage", table.key, busy,
                                     "cumulative", "Counts since server start or the last reset; a zero is not "
                                     "proof that an index is unused." + since)
            m.add(f"Recorded row operations on {table.key}", busy + "." + since, relationship="confirmed",
                  effect="observed", objects=[node], evidence=[evidence], category="workload")
        families = [family for family in inspection.digest_families if table.key in family["tables"]]
        for family in families:
            evidence = m.observation("performance_schema.events_statements_summary_by_digest", table.key,
                                     f"{family['executions']:,} executions, last seen {family['last_seen']}: "
                                     f"{family['digest_text']}", "historical",
                                     "A name match on normalized statement text; history is not a forecast.")
            m.add(f"A frequent statement family names {table.name}",
                  f"{family['executions']:,} executions recorded, last seen {family['last_seen']}.",
                  relationship="possible", effect="observed", objects=[node], evidence=[evidence],
                  category="workload")


# -- assembly ------------------------------------------------------------------

_SCRIPT_CONTEXT = ("ALTER", "CREATE", "DROP", "TRUNCATE", "RENAME", "SET", "USE")


def first_word(facts: StatementFacts) -> str:
    text = (facts.submitted_sql or facts.raw_sql).split(None, 1)
    return text[0].upper() if text else ""


def uses_another_database(all_facts: list[StatementFacts], index: int) -> bool:
    """An earlier USE changes which schema unqualified names mean."""
    return any(first_word(facts) == "USE" for facts in all_facts[:index])


def readable_facts(facts: StatementFacts) -> tuple[StatementFacts, Change | None, bool]:
    """(facts, change, read_by_map) for the statement. A statement the validator could
    not read can still be mapped when the map reads its clauses itself; validation
    results are not affected."""
    if facts.analysis_status == ANALYSED:
        return facts, describe_change(facts), False
    if facts.analysis_status == UNREADABLE:
        read = read_unreadable(facts.submitted_sql or facts.raw_sql)
        if read is not None:
            return replace(facts, analysis_status=ANALYSED, statement_type=read[0]), read[1], True
    return facts, None, False


def not_mapped_reason(facts: StatementFacts) -> str | None:
    if facts.analysis_status != ANALYSED:
        return "The validator does not analyse this statement, so nothing about it was established."
    return None


def map_statement(all_facts: list[StatementFacts], index: int, connection=None, database: str | None = None,
                  *, workload: bool = False) -> dict:
    """The map of one statement, shared by the local route and the connector. The
    database is read only when the statement is mapped, names something, and no earlier
    USE would make unqualified names mean another schema."""
    _, change, _ = readable_facts(all_facts[index])
    inspection = None
    if (connection is not None and database and change is not None and (change.operations or change.reads)
            and not uses_another_database(all_facts, index)):
        inspection = inspect(connection, database, change, workload=workload)
    return build_map(all_facts, index, inspection)


def build_map(all_facts: list[StatementFacts], index: int, inspection: Inspection | None = None) -> dict:
    """The map of statement all_facts[index]. inspection is None for a map from SQL only."""
    facts, change, read_by_map = readable_facts(all_facts[index])
    server = inspection.server if inspection else None
    m = _Map(server.series if server else None, server.patch if server else None,
             inspection.collected_at if inspection else None)
    reason = not_mapped_reason(facts)
    change = Change() if change is None else change
    statement = m.node("statement", "statement", f"{facts.statement_type} (statement {index + 1})")

    supported = server is None or server.flavor == "unknown" and server.version is None or server.series
    schema_change = facts.statement_type in ("ALTER", "CREATE", "DROP", "TRUNCATE")
    fk_evidence = _fk_edges(m, inspection) if inspection else {}
    changes, altered = [], set()

    def key_of(operation: Operation) -> str:
        key = inspection.targets.get(operation.table) if inspection else None
        return key or ".".join(part for part in (operation.table.schema, operation.table.name) if part)

    with_table = [operation for operation in change.operations if operation.table is not None]
    per_table = {}
    for operation in with_table:
        per_table[key_of(operation)] = per_table.get(key_of(operation), 0) + 1
    def dropped_names(kind: str) -> set[tuple[str, str]]:
        return {(key_of(operation), (operation.name or "").lower()) for operation in with_table
                if operation.kind == kind}

    m.dropped_indexes = dropped_names("drop_index")
    m.dropped_foreign_keys = dropped_names("drop_foreign_key")
    m.dropped_constraints = dropped_names("drop_constraint")
    keys_replaced = {key_of(operation) for operation in with_table if operation.kind == "add_primary_key"}
    if inspection:
        dropped = {key_of(operation) for operation in with_table if operation.kind == "drop_table"}
        m.gone_fks = {index for index, fk in enumerate(inspection.foreign_keys)
                      if fk["child"] in dropped or (fk["child"], fk["name"].lower()) in m.dropped_foreign_keys | m.dropped_constraints}

    for operation in change.operations:
        if operation.table is None:
            changes.append({"kind": operation.kind, "table": None, "label": _label(operation)})
            continue
        key = inspection.targets.get(operation.table) if inspection else None
        table = inspection.tables.get(key) if inspection else None
        key = key or ".".join(part for part in (operation.table.schema, operation.table.name) if part)
        node = _table_node(m, key, table)
        changes.append({"kind": operation.kind, "table": key, "label": _label(operation)})
        row_change = operation.kind in _ROW_KINDS
        m.edge(statement, node, _KIND_LABELS.get(operation.kind, operation.kind).lower(),
               "confirmed" if operation.details.get("certain", True) else "possible", [m.sql_evidence()], "change")
        if inspection and table is not None and table.status != CONFIRMED:
            table = None
        if not supported or operation.kind == "unsupported_clause":
            continue
        if row_change:
            if inspection and table is not None:
                _row_operation(m, inspection, table, node, operation, fk_evidence)
            continue
        if schema_change:
            alter = facts.statement_type == "ALTER"
            _schema_operation(m, inspection, table, node, operation, fk_evidence,
                              combined=alter and per_table[key_of(operation)] > 1, alter=alter,
                              replaces_key=key_of(operation) in keys_replaced)
            if key not in altered and operation.kind != "drop_view":
                altered.add(key)
                related = sorted({fk["parent"] if fk["child"] == key else fk["child"]
                                  for fk in (inspection.foreign_keys if inspection else [])
                                  if key in (fk["parent"], fk["child"])} - {key})
                _metadata_lock(m, node, key, related)

    if inspection:
        for trigger in inspection.triggers:
            node = f"table:{trigger['table']}"
            other = m.node(f"trigger:{trigger['name']}", "trigger", trigger["name"])
            if node in m.nodes and not any(edge["to"] == other for edge in m.edges):
                m.edge(node, other, f"has a {trigger['timing']} {trigger['event']} trigger", "confirmed",
                       [m.metadata("information_schema.TRIGGERS", trigger["table"],
                                   f"{trigger['timing']} {trigger['event']} trigger {trigger['name']}.")],
                       "trigger")
        for table_key in {operation["table"] for operation in changes if operation["table"]}:
            if f"table:{table_key}" in m.nodes:
                _views_of(m, inspection, table_key, f"table:{table_key}")
        _observations(m, inspection)

    for name in change.reads:
        key = ".".join(part for part in (name.schema, name.name) if part)
        if inspection:
            schema = name.schema or inspection.database
            key = f"{schema}.{name.name}"
        node = _table_node(m, key, inspection.tables.get(key) if inspection else None)
        if not any(edge["to"] == node and edge["from"] == statement for edge in m.edges):
            m.edge(statement, node, "reads or refers to", "confirmed", [m.sql_evidence()], "read")

    if schema_change and altered and supported:
        m.add("The statement commits implicitly",
              "A schema change commits the current transaction and cannot be rolled back with it.",
              relationship="statement", effect="documented", objects=[statement],
              evidence=[m.manual(ddl_rules.IMPLICIT_COMMIT, "Statements that cause an implicit commit")],
              category="execution")
        m.add("Replicas apply the change after the source",
              "An online DDL runs on a replica only after it has finished on the source, so a long change can "
              "delay the replica. Whether this server has replicas was not checked.", relationship="statement",
              effect="possible", objects=[statement],
              evidence=[m.manual(ddl_rules.REPLICATION, "Online DDL limitations: replication")],
              category="execution")

    # -- what was not established ------------------------------------------------
    if reason:
        m.gap("statement", "unsupported", reason, why="An empty map here says nothing about safety.",
              next_step="Review this statement by hand.")
    if read_by_map:
        m.gap("statement", INCOMPLETE, "The risk review could not read this statement, so the map read its "
              "clauses on its own. Whether MySQL accepts the statement was not checked.",
              why="The risk review's result for this statement does not describe what it changes.",
              next_step="Confirm the statement on a test copy of the table.")
    for text in change.unsupported:
        m.gap("statement", "unsupported", text, why="What this part changes is not on the map.",
              next_step="Review this part by hand.")
    if inspection is None and not (change.operations or change.reads):
        m.gap("database", NOT_INSPECTED, "No database was read, because no object was identified in the statement.",
              why="Nothing about the objects this statement touches is known.",
              next_step="Review this statement by hand.")
    elif inspection is None:
        m.gap("database", NOT_INSPECTED, "No database was inspected: the map comes from the SQL text only.",
              why="Dependencies, the server version and the storage engine are unknown.",
              next_step="Connect, choose a database and build the map again.")
    else:
        for check in inspection.checks:
            if check.status not in (CONFIRMED, NOT_FOUND):
                m.gap(check.area, check.status, check.detail, check.table)
    if uses_another_database(all_facts, index):
        m.gap("database", NOT_INSPECTED, "An earlier USE statement names another schema, so no database "
              "was inspected for this statement.", why="The map could have described the wrong table.",
              next_step="Choose that database, remove the USE line and build the map again.")
    if any(first_word(other) in _SCRIPT_CONTEXT for other in all_facts[:index]):
        m.gap("script", NOT_INSPECTED, "An earlier statement in this script changes the schema or session. "
              "The map reads the server as it is now, not as that statement would leave it.",
              why="Objects and settings may differ when this statement runs.",
              next_step="Map this statement again after the earlier ones are applied.")
    if change.operations:
        m.gap("application", NOT_INSPECTED, "Application code, ORM mappings, reports, jobs and replication "
              "consumers were not inspected.", why="Most users of a table are outside the database.",
              next_step="Search the application repositories for the table and column names.")
        m.gap("replication", NOT_INSPECTED, "Replication topology and lag were not assessed.",
              why="A long change can delay replicas, and downstream consumers can break.",
              next_step="Check replica status and lag before and during the change.")
        m.gap("data", NOT_INSPECTED, "No row was read: existing values, duplicates and affected row counts "
              "are unknown.", why="Data decides whether constraints pass and how much changes.",
              next_step="Run your own read-only counts on a replica.")

    consequence_objects = {identifier for item in m.consequences for identifier in item["objects"]}
    for identifier in consequence_objects - set(m.nodes):
        kind, _, label = identifier.partition(":")
        m.node(identifier, kind, label)

    if reason or (change.unsupported and all(o.kind == "unsupported_clause" for o in change.operations)):
        status = "not_mapped"
    else:
        unfollowed = any(gap["area"] in ("view_target", "column_name", "ddl_behaviour") for gap in m.gaps)
        status = "partial" if change.unsupported or unfollowed or read_by_map else "mapped"
    return {
        "map_version": MAP_VERSION,
        "status": status,
        "source": "database" if inspection else "sql_only",
        "generated_at": now(),
        "collected_at": inspection.collected_at if inspection else None,
        "server": {"version": server.version, "series": server.series} if server and server.version else None,
        "database": inspection.database if inspection else None,
        "statement": {"number": index + 1, "of": len(all_facts), "type": facts.statement_type,
                      "sql": facts.submitted_sql or facts.raw_sql,
                      "requested_algorithm": change.algorithm, "requested_lock": change.lock},
        "changes": changes,
        "nodes": list(m.nodes.values()),
        "edges": m.edges,
        "consequences": m.consequences,
        "evidence": [{key: value for key, value in item.items() if key != "key"} for item in m.evidence.values()],
        "checks": [{"area": c.area, "status": c.status, "detail": c.detail, "table": c.table}
                   for c in (inspection.checks if inspection else [])],
        "gaps": m.gaps,
    }
