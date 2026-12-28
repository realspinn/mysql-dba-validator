"""Documented MySQL 8.0 and 8.4 InnoDB online DDL behaviour, used by the consequence map.

Every entry states what the reference manual says an operation is eligible for, never
what a server will do: table state the map does not read (row format limits, row
versions, existing values) can still rule an algorithm out. Nothing here is used by
the risk score.
"""

from __future__ import annotations

from .change_operations import Operation

MANUAL = "https://dev.mysql.com/doc/refman/{series}/en/"
ONLINE_DDL = "innodb-online-ddl-operations.html"
METADATA_LOCKING = "metadata-locking.html"
FOREIGN_KEYS = "create-table-foreign-keys.html"
TRIGGER_CASCADES = "stored-program-restrictions.html"
VIEWS = "create-view.html"
ALTER_TABLE = "alter-table.html"
REPLICATION = "innodb-online-ddl-limitations.html"
IMPLICIT_COMMIT = "implicit-commit.html"

INSTANT = "instant"
INPLACE = "inplace"
INPLACE_REBUILD = "inplace_rebuild"
COPY = "copy"
DEPENDS = "depends"

SUMMARY = {
    INSTANT: "Documented as eligible for INSTANT: a metadata change, without rebuilding the table.",
    INPLACE: "Documented as supported INPLACE without a table rebuild, with concurrent reads and writes.",
    INPLACE_REBUILD: "Documented as INPLACE with a table rebuild; concurrent reads and writes are permitted, "
                     "but the rebuild reads and rewrites the whole table.",
    COPY: "Documented as requiring a table copy; writes to the table are blocked while it runs.",
    DEPENDS: "The documented algorithm depends on facts the map could not establish.",
}


def _add_column(operation: Operation, table_info: dict, patch: int | None, series: str):
    details = operation.details
    conditions = []
    if details.get("auto_increment"):
        return DEPENDS, ["Adding an AUTO_INCREMENT column is documented as INPLACE with a table rebuild, without "
                         "concurrent writes (at least LOCK=SHARED)."]
    if details.get("generated") == "STORED":
        return COPY, []
    if details.get("primary_key") or details.get("unique"):
        return DEPENDS, ["The column definition also adds a key, which is a separate index operation."]
    position = details.get("position")
    if series == "8.0" and patch is not None:
        if patch < 12:
            return INPLACE_REBUILD, ["INSTANT ADD COLUMN starts at MySQL 8.0.12."]
        if patch < 29 and position:
            return INPLACE_REBUILD, ["Before MySQL 8.0.29, INSTANT adds a column only at the end of the table."]
    if str(table_info.get("ROW_FORMAT", "")).upper() == "COMPRESSED":
        return INPLACE_REBUILD, ["INSTANT is not available for ROW_FORMAT=COMPRESSED."]
    conditions.append("INSTANT is not available if the table has a FULLTEXT index, has reached 64 row "
                      "versions, or would exceed the maximum row size.")
    return INSTANT, conditions


def _drop_column(operation: Operation, table_info: dict, patch: int | None, series: str,
                 indexes: dict[str, dict]):
    column = operation.columns[0].lower() if operation.columns else ""
    holding = sorted(name for name, index in indexes.items()
                     if column in (part.lower() for part in index["columns"]))
    if "PRIMARY" in holding:
        return DEPENDS, ["The column is part of the primary key; MySQL can require a table copy."]
    if holding:
        return INPLACE_REBUILD, [f"INSTANT is not available for a column that is part of an index "
                                 f"({', '.join(holding)})."]
    if series == "8.0" and patch is not None and patch < 29:
        return INPLACE_REBUILD, ["INSTANT DROP COLUMN starts at MySQL 8.0.29."]
    if str(table_info.get("ROW_FORMAT", "")).upper() == "COMPRESSED":
        return INPLACE_REBUILD, ["INSTANT is not available for ROW_FORMAT=COMPRESSED."]
    return INSTANT, ["INSTANT is not available if the column is part of an index, the table has a FULLTEXT "
                     "index or has reached 64 row versions."]


_INTEGERS = frozenset({"tinyint", "smallint", "mediumint", "int", "bigint"})
# Type names information_schema reports as written, so a difference in them is a real one.
_PLAIN_TYPES = _INTEGERS | frozenset({
    "decimal", "float", "double", "char", "varchar", "binary", "varbinary", "tinytext", "text", "mediumtext",
    "longtext", "tinyblob", "blob", "mediumblob", "longblob", "date", "datetime", "timestamp", "time", "json"})
_TEXT_TYPES = frozenset({"char", "varchar", "tinytext", "text", "mediumtext", "longtext", "enum", "set"})


def _type_change_is_certain(old: str, new: str) -> bool:
    """Whether two differing type spellings are certainly two different types."""
    old_base, new_base = (text.split("(")[0].split()[0] for text in (old, new))
    if old_base not in _PLAIN_TYPES or new_base not in _PLAIN_TYPES:
        return False  # ENUM, SET and synonyms such as INTEGER, BOOL or NUMERIC
    if old_base != new_base:
        return True
    if old_base in _INTEGERS:  # display width only changes the text
        return ("unsigned" in old) != ("unsigned" in new)
    return ("(" in old) == ("(" in new)  # an omitted length can be the current one


def _modify_column(operation: Operation, column: dict | None):
    """Only the cases the column's current definition establishes."""
    if column is None:
        return DEPENDS, ["The current column definition was not read."]
    details = operation.details
    old_type = " ".join(str(column.get("COLUMN_TYPE", "")).lower().split())
    new_type = details.get("type", "")
    nullable = str(column.get("IS_NULLABLE", "")).upper() == "YES"
    new_nullable = not (details.get("not_null") or details.get("primary_key"))
    if not old_type or not new_type:
        return DEPENDS, []
    if details.get("charset"):
        return DEPENDS, ["The definition names a character set or collation; changing either can need a "
                         "table copy."]
    if new_type.replace(" ", "") != old_type.replace(" ", ""):
        if old_type.startswith("varchar(") and new_type.startswith("varchar("):
            return DEPENDS, ["VARCHAR extension is INPLACE only while the number of length bytes is unchanged "
                             "(up to 255 bytes, or 256 bytes and more); shrinking or crossing that needs COPY."]
        if not _type_change_is_certain(old_type, new_type):
            return DEPENDS, ["The type is written differently from the current definition. Whether it is a "
                             "different type was not established."]
        return COPY, ["The column type differs from the current definition; a data type change is documented "
                      "as COPY only."]
    if nullable != new_nullable:
        conditions = (["Making a column NOT NULL needs strict SQL mode and fails if the column holds NULL "
                       "values. Existing values were not read."] if not new_nullable else [])
        if old_type.split("(")[0] in _TEXT_TYPES:
            conditions.append("Without CHARACTER SET, a modified text column takes the table default; if that "
                              "differs from the column's, a table copy is needed. It was not compared.")
        return INPLACE_REBUILD, conditions
    return DEPENDS, ["The type text and nullability match the current column; other attributes (default, "
                     "collation, order) were not compared."]


def algorithm(operation: Operation, *, series: str, patch: int | None, table_info: dict,
              column: dict | None, indexes: dict[str, dict] | None = None) -> tuple[str, list[str]] | None:
    """(documented algorithm, conditions) for one schema operation, or None when the
    operation has no online DDL entry here."""
    kind = operation.kind
    if kind == "add_column":
        return _add_column(operation, table_info, patch, series)
    if kind == "drop_column":
        return _drop_column(operation, table_info, patch, series, indexes or {})
    if kind == "modify_column":
        return _modify_column(operation, column)
    if kind == "rename_column":
        if series == "8.0" and patch is not None and patch < 28:
            return INPLACE, ["INSTANT RENAME COLUMN starts at MySQL 8.0.28."]
        return INSTANT, ["A column referenced by another table's foreign key is renamed INPLACE, not INSTANT."]
    if kind in ("add_index", "add_unique_index"):
        return INPLACE, (["The statement fails if existing rows hold duplicate values. Rows were not read."]
                         if kind == "add_unique_index" else [])
    if kind in ("drop_index", "rename_index", "drop_foreign_key"):
        return INPLACE, []
    if kind == "set_default":
        return INSTANT, []
    if kind == "add_fulltext_index":
        return DEPENDS, ["A FULLTEXT index is built INPLACE without concurrent writes; the first one can "
                         "rebuild the table."]
    if kind == "add_spatial_index":
        return DEPENDS, ["A SPATIAL index is built INPLACE without concurrent writes."]
    if kind == "add_primary_key":
        return INPLACE_REBUILD, ["Adding a primary key rebuilds the table; it fails on duplicate or, in strict "
                                 "mode, NULL values. Rows were not read."]
    if kind == "drop_primary_key":
        return COPY, ["Dropping a primary key without adding another in the same statement needs COPY."]
    if kind == "add_foreign_key":
        return DEPENDS, ["INPLACE only when foreign_key_checks is disabled in the session that runs the "
                         "statement; otherwise COPY. That session's setting is not known here."]
    if kind == "rename_table":
        return INSTANT, []
    return None
