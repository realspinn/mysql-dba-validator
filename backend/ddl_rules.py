"""Documented MySQL 8.0 and 8.4 InnoDB online DDL behaviour, used by the consequence map.

Every entry states what the reference manual says an operation is eligible for, never
what a server will do: table state the map does not read (row format limits, row
versions, existing values) can still rule an algorithm out. Nothing here is used by
the risk score.
"""

from __future__ import annotations

import re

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
# Most bytes one character can take, per character set.
_CHARACTER_BYTES = {"utf8mb4": 4, "utf8mb3": 3, "utf8": 3, "latin1": 1, "ascii": 1, "cp1252": 1, "binary": 1,
                    "ucs2": 2, "utf16": 4, "utf32": 4}
# The only spellings whose difference is certainly a difference of type. A length on TEXT
# or BLOB lets MySQL pick another of those types, and any other word is not understood here.
_KNOWN_TYPE = re.compile(
    r"(?:(?:tinyint|smallint|mediumint|int|bigint|float|double|decimal(?:\(\d+,\d+\))?)(?: unsigned)?(?: zerofill)?"
    r"|(?:char|varchar|binary|varbinary|datetime|timestamp|time)(?:\(\d+\))?"
    r"|tinytext|text|mediumtext|longtext|tinyblob|blob|mediumblob|longblob|date|json)")
_SIZED = re.compile(r"^(varchar|varbinary)\((\d+)\)$")


def _canonical_type(text: str) -> str:
    """One spelling for spellings MySQL treats as the same column type. REAL is left
    alone: it means FLOAT under the REAL_AS_FLOAT sql_mode."""
    text = " ".join(text.lower().split()).replace(" (", "(")
    text = re.sub(r" signed\b", "", text)
    if text.endswith(" zerofill") and " unsigned" not in text:
        text = text[:-len(" zerofill")] + " unsigned zerofill"
    text = re.sub(r"^integer\b", "int", text)
    text = re.sub(r"^(numeric|dec|fixed)\b", "decimal", text)
    text = re.sub(r"^(bool|boolean)$", "tinyint(1)", text)
    text = re.sub(r"^double precision\b", "double", text)
    text = re.sub(r"^decimal(?!\()", "decimal(10,0)", text)
    text = re.sub(r"^decimal\((\d+)\)", r"decimal(\1,0)", text)
    text = re.sub(r"^(datetime|timestamp|time)\(0\)", r"\1", text)
    text = re.sub(r"^float\((\d+)\)", lambda m: "float" if int(m[1]) <= 24 else "double", text)
    if not text.startswith("tinyint(1)"):  # display width changes only the text
        text = re.sub(r"^(tinyint|smallint|mediumint|int|bigint)\(\d+\)", r"\1", text)
    return text.replace("tinyint(1)", "tinyint").replace(", ", ",")


def _type_change_is_certain(old: str, new: str) -> bool:
    """Whether two differing canonical spellings are certainly two different types."""
    if not (_KNOWN_TYPE.fullmatch(old) and _KNOWN_TYPE.fullmatch(new)):
        return False  # ENUM, SET, REAL, TEXT(n) and words this does not understand
    old_base, new_base = (text.split("(")[0].split()[0] for text in (old, new))
    if old_base != new_base or old_base in _INTEGERS or old_base in ("datetime", "timestamp", "time"):
        return True  # for temporal types an omitted precision is 0, and (0) is already removed
    return ("(" in old) == ("(" in new)  # an omitted length can be the current one


def _length_change(old: re.Match, new: re.Match, column: dict) -> tuple[str, list[str]]:
    """VARCHAR or VARBINARY to another length of the same type."""
    base, old_length, new_length = old[1], int(old[2]), int(new[2])
    width = 1 if base == "varbinary" else _CHARACTER_BYTES.get(str(column.get("CHARACTER_SET_NAME")))
    if width is None:
        return DEPENDS, ["The most bytes a character takes in this column's character set is not known here."]
    in_place = new_length > old_length and (old_length * width <= 255) == (new_length * width <= 255)
    if base == "varbinary":
        measured = ("ran INPLACE" if in_place else "needed a table copy")
        return DEPENDS, ["The manual describes length changes for VARCHAR only, not VARBINARY. On MySQL 8.0.45 "
                         f"and 8.4.13 test servers, a change of this shape {measured}."]
    if new_length < old_length:
        return COPY, ["Decreasing a VARCHAR length is documented as needing a table copy."]
    size = f"{old_length * width} to {new_length * width} bytes"
    if in_place:
        return INPLACE, [f"The length stays in the same length-byte range ({size})."]
    return COPY, [f"The length crosses 256 bytes ({size}), so the number of length bytes changes."]


def _modify_column(operation: Operation, column: dict | None, table_info: dict, in_primary_key: bool):
    """Only the cases the column's current definition establishes."""
    if column is None:
        return DEPENDS, ["The current column definition was not read."]
    details = operation.details
    old_text, new_text = str(column.get("COLUMN_TYPE", "")), details.get("type", "")
    nullable = str(column.get("IS_NULLABLE", "")).upper() == "YES"
    # A primary key column stays NOT NULL whether or not the definition says so.
    new_nullable = not (details.get("not_null") or details.get("primary_key") or in_primary_key)
    if not old_text or not new_text:
        return DEPENDS, []
    if details.get("other_clause") or column.get("GENERATION_EXPRESSION"):
        return DEPENDS, ["The definition involves a generated expression, a check, a key or a storage option, "
                         "which this does not assess."]
    if details.get("charset"):
        return DEPENDS, ["The definition names a character set or collation; changing either can need a "
                         "table copy."]
    # Without CHARACTER SET or COLLATE, a modified text column takes the table's default.
    collation = column.get("COLLATION_NAME")
    if column.get("CHARACTER_SET_NAME") and (not collation or collation != table_info.get("TABLE_COLLATION")):
        return DEPENDS, ["The column's collation differs from the table default, or was not read. The statement "
                         "does not name one, so the column would take the table default."]
    old_type, new_type = _canonical_type(old_text), _canonical_type(new_text)
    strict = ([] if new_nullable or not nullable else
              ["Making a column NOT NULL needs strict SQL mode and fails if the column holds NULL values. "
               "Existing values were not read."])
    if new_type != old_type:
        old_sized, new_sized = _SIZED.match(old_type), _SIZED.match(new_type)
        if old_sized and new_sized and old_sized[1] == new_sized[1]:
            kind, conditions = _length_change(old_sized, new_sized, column)
            if nullable != new_nullable and kind == INPLACE:
                kind = INPLACE_REBUILD
            return kind, conditions + strict
        if not _type_change_is_certain(old_type, new_type):
            return DEPENDS, ["The type is written differently from the current definition. Whether it is a "
                             "different type was not established."]
        return COPY, ["The column type differs from the current definition; a data type change is documented "
                      "as COPY only."]
    if nullable != new_nullable:
        return INPLACE_REBUILD, strict
    if details.get("position"):
        return INPLACE_REBUILD, []  # same type and nullability: only the order changes
    return DEPENDS, ["The type and nullability match the current column; other attributes (default, order) "
                     "were not compared."]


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
        primary = [name.lower() for name in (indexes or {}).get("PRIMARY", {}).get("columns", ()) if name]
        kind, conditions = _modify_column(operation, column, table_info,
                                          bool(operation.columns) and operation.columns[0].lower() in primary)
        position = operation.details.get("position")
        if position and kind != COPY:
            # A position adds a rebuild. It never settles what was not established.
            kind = INPLACE_REBUILD if kind == INPLACE else kind
            conditions = conditions + ["Changing the column order rebuilds the table."]
        return kind, conditions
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
