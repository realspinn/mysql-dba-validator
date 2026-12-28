"""What an analysed statement would change, read for the consequence map.

Pure text reading: no database access, no scoring. The parser's facts stay the source
for validation results; this module exists because a map needs what they do not carry:
the table an index or constraint change belongs to, each ALTER TABLE clause, and which
tables a multi-table write modifies rather than only reads. Schema changes are read
from the submitted tokens, clause by clause; a clause that is not recognised is
reported as unsupported, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.tokens import Token, TokenType

from .parser import StatementFacts, has_executable_comment, statement_chunks


@dataclass(frozen=True)
class TableName:
    schema: str | None
    name: str


@dataclass
class Operation:
    kind: str
    table: TableName | None = None
    columns: tuple[str, ...] = ()
    # Index, constraint or new object name, when the clause has one.
    name: str | None = None
    details: dict = field(default_factory=dict)


@dataclass
class Change:
    operations: list[Operation] = field(default_factory=list)
    # Tables the statement only reads (joins, subqueries, referenced parents).
    reads: list[TableName] = field(default_factory=list)
    algorithm: str | None = None
    lock: str | None = None
    unsupported: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Word:
    text: str
    upper: str  # "" for a quoted identifier or a string, so it is never a keyword
    identifier: bool


def _words(sql: str) -> list[_Word]:
    tokens: list[Token] = Dialect.get_or_raise("mysql").tokenize(sql)
    words = []
    for token in tokens:
        if token.token_type == TokenType.SEMICOLON:
            continue
        if token.token_type == TokenType.STRING:
            words.append(_Word(token.text, "", False))
        elif token.token_type == TokenType.IDENTIFIER:
            words.append(_Word(token.text, "", True))
        else:
            # The tokenizer joins some keyword pairs ("PRIMARY KEY") into one token.
            for part in token.text.split():
                words.append(_Word(part, part.upper(), True))
    return words


class _Reader:
    def __init__(self, words: list[_Word]):
        self.words = words
        self.at = 0

    @property
    def done(self) -> bool:
        return self.at >= len(self.words)

    def peek(self, offset: int = 0) -> str:
        index = self.at + offset
        return self.words[index].upper if index < len(self.words) else ""

    def take(self, *keywords: str) -> bool:
        """Consume the keyword sequence if it comes next."""
        if all(self.peek(i) == word for i, word in enumerate(keywords)):
            self.at += len(keywords)
            return True
        return False

    def name(self) -> str | None:
        if self.done or not self.words[self.at].identifier or self.words[self.at].text in "(),.=":
            return None
        self.at += 1
        return self.words[self.at - 1].text

    def table(self) -> TableName | None:
        if self.peek() == "IF":  # MySQL has no ALTER TABLE IF EXISTS
            return None
        first = self.name()
        if first is None:
            return None
        if self.take("."):
            second = self.name()
            return TableName(first, second) if second and self.peek() != "." else None
        return TableName(None, first)

    def group(self) -> list[list[_Word]] | None:
        """A parenthesised list, split on its top-level commas."""
        if not self.take("("):
            return None
        parts, current, depth = [], [], 0
        while not self.done:
            word = self.words[self.at]
            self.at += 1
            if word.upper == ")" and depth == 0:
                parts.append(current)
                return parts
            if word.upper == "," and depth == 0:
                parts.append(current)
                current = []
                continue
            depth += {"(": 1, ")": -1}.get(word.upper, 0)
            current.append(word)
        return None

    def rest(self) -> list[_Word]:
        rest, self.at = self.words[self.at:], len(self.words)
        return rest


def _split_clauses(words: list[_Word]) -> list[list[_Word]]:
    clauses, current, depth = [], [], 0
    for word in words:
        if word.upper == "," and depth == 0:
            clauses.append(current)
            current = []
            continue
        depth += {"(": 1, ")": -1}.get(word.upper, 0)
        current.append(word)
    clauses.append(current)
    return clauses


def _top_level(words: list[_Word]) -> list[str]:
    """Keywords outside any parentheses (a column definition's own attributes)."""
    out, depth = [], 0
    for word in words:
        if word.upper == ")":
            depth -= 1
        if depth == 0:
            out.append(word.upper)
        if word.upper == "(":
            depth += 1
    return out


def _has(keywords: list[str], *sequence: str) -> bool:
    size = len(sequence)
    return any(tuple(keywords[i:i + size]) == sequence for i in range(len(keywords) - size + 1))


def _column_attributes(words: list[_Word]) -> dict:
    """Facts of a column definition that change what MySQL has to do."""
    keywords = _top_level(words)
    not_null = _has(keywords, "NOT", "NULL")
    return {
        "type": _type_text(words),
        "not_null": not_null,
        "explicit_null": not not_null and "NULL" in keywords and not _has(keywords, "DEFAULT", "NULL"),
        "has_default": "DEFAULT" in keywords,
        "auto_increment": "AUTO_INCREMENT" in keywords,
        "primary_key": _has(keywords, "PRIMARY", "KEY"),
        "unique": "UNIQUE" in keywords,
        "generated": ("STORED" if "STORED" in keywords else "VIRTUAL") if "AS" in keywords else None,
        "position": "first" if "FIRST" in keywords else "after" if "AFTER" in keywords else None,
        "charset": bool({"CHARACTER", "CHARSET", "COLLATE"} & set(keywords)),
        # Clauses that add something beyond the type, nullability and default.
        "other_clause": bool({"AS", "CHECK", "KEY", "UNIQUE", "COLUMN_FORMAT", "STORAGE", "SRID",
                              "ENGINE_ATTRIBUTE", "SECONDARY_ENGINE_ATTRIBUTE"} & set(keywords)),
    }


_ATTRIBUTE_STARTS = frozenset({
    "NOT", "NULL", "DEFAULT", "AUTO_INCREMENT", "PRIMARY", "UNIQUE", "COMMENT", "COLLATE",
    "AFTER", "FIRST", "AS", "GENERATED", "CHARACTER", "CHARSET", "ON", "REFERENCES", "CHECK",
    "INVISIBLE", "VISIBLE", "KEY",
})


def _type_text(words: list[_Word]) -> str:
    out, depth = "", 0
    for word in words:
        if depth == 0 and word.upper in _ATTRIBUTE_STARTS:
            break
        text = word.text.lower()
        if out and word.upper not in ("(", ")", ",") and not out.endswith(("(", ",")):
            out += " "
        out += text
        depth += {"(": 1, ")": -1}.get(word.upper, 0)
    return out


def _key_columns(parts: list[list[_Word]] | None) -> tuple[str, ...] | None:
    """Column names of an index or key list; None when a part is an expression."""
    if not parts:
        return None
    names = []
    for part in parts:
        if not part or not part[0].identifier or part[0].upper == "(":
            return None
        names.append(part[0].text)
    return tuple(names)


def _index_name(reader: _Reader) -> str | None:
    name = None if reader.peek() in ("(", "USING") else reader.name()
    if reader.take("USING"):
        reader.name()
    return name


_INDEX_KINDS = {"UNIQUE": "add_unique_index", "FULLTEXT": "add_fulltext_index", "SPATIAL": "add_spatial_index"}


def _references(reader: _Reader) -> dict | None:
    if not reader.take("REFERENCES"):
        return None
    parent = reader.table()
    columns = _key_columns(reader.group())
    if parent is None or columns is None:
        return None
    keywords = _top_level(reader.rest())
    actions = {}
    for event in ("DELETE", "UPDATE"):
        for index in range(len(keywords) - 2):
            if keywords[index:index + 2] == ["ON", event]:
                action = keywords[index + 2]
                if action in ("SET", "NO"):
                    action += " " + (keywords[index + 3] if index + 3 < len(keywords) else "")
                actions[event.lower()] = action
    return {"parent": parent, "parent_columns": columns, "actions": actions}


def _add_clause(reader: _Reader, table: TableName) -> list[Operation] | None:
    if reader.take("COLUMN"):
        return _add_columns(reader, table)
    constraint = None
    if reader.take("CONSTRAINT"):
        if reader.peek() not in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK"):
            constraint = reader.name()
    if reader.take("PRIMARY", "KEY"):
        _index_name(reader)
        columns = _key_columns(reader.group())
        return [Operation("add_primary_key", table, columns)] if columns else None
    if reader.take("FOREIGN", "KEY"):
        name = None if reader.peek() == "(" else reader.name()
        columns = _key_columns(reader.group())
        references = _references(reader)
        if not columns or references is None:
            return None
        return [Operation("add_foreign_key", table, columns, constraint or name, references)]
    if reader.take("CHECK"):
        return [Operation("add_check", table, name=constraint)]
    if reader.peek() in ("INDEX", "KEY", "UNIQUE", "FULLTEXT", "SPATIAL"):
        kind = _INDEX_KINDS.get(reader.peek(), "add_index")
        if reader.peek() in _INDEX_KINDS:
            reader.at += 1
        if reader.peek() in ("INDEX", "KEY"):
            reader.at += 1
        name = _index_name(reader)
        columns = _key_columns(reader.group())
        # A functional or expression index: its columns are not read.
        return [Operation(kind, table, columns, name or constraint)] if columns else None
    if reader.peek() == "PARTITION" or constraint is not None:
        return None
    return _add_columns(reader, table)


def _add_columns(reader: _Reader, table: TableName) -> list[Operation] | None:
    if reader.peek() == "(":
        operations = []
        for part in reader.group() or []:
            inner = _Reader(part)
            column = inner.name()
            if column is None or part[0].upper in ("INDEX", "KEY", "UNIQUE", "PRIMARY", "CONSTRAINT",
                                                    "FOREIGN", "CHECK", "FULLTEXT", "SPATIAL"):
                return None
            operations.append(Operation("add_column", table, (column,), details=_column_attributes(inner.rest())))
        return operations or None
    column = reader.name()
    definition = reader.rest()
    if column is None or not definition:
        return None
    return [Operation("add_column", table, (column,), details=_column_attributes(definition))]


def _alter_clause(words: list[_Word], table: TableName, change: Change) -> list[Operation] | None:
    reader = _Reader(words)
    for option in ("ALGORITHM", "LOCK"):
        if reader.take(option):
            reader.take("=")
            value = reader.name()
            if value is None or not reader.done:
                return None
            setattr(change, option.lower(), value.upper())
            return []
    if reader.take("ADD"):
        operations = _add_clause(reader, table)
    elif reader.take("DROP"):
        operations = _drop_clause(reader, table)
    elif reader.take("MODIFY"):
        reader.take("COLUMN")
        column = reader.name()
        definition = reader.rest()
        operations = ([Operation("modify_column", table, (column,), details=_column_attributes(definition))]
                      if column and definition else None)
    elif reader.take("CHANGE"):
        reader.take("COLUMN")
        old, new = reader.name(), reader.name()
        definition = reader.rest()
        operations = ([Operation("modify_column", table, (old,), new if new.lower() != old.lower() else None,
                                 _column_attributes(definition))]
                      if old and new and definition else None)
    elif reader.take("RENAME", "COLUMN"):
        old = reader.name()
        new = reader.name() if reader.take("TO") else None
        operations = [Operation("rename_column", table, (old,), new)] if old and new else None
    elif reader.take("RENAME", "INDEX") or reader.take("RENAME", "KEY"):
        old = reader.name()
        new = reader.name() if reader.take("TO") else None
        operations = [Operation("rename_index", table, name=old)] if old and new else None
    elif reader.take("RENAME"):
        reader.take("TO") or reader.take("AS")
        new_table = reader.table()
        operations = [Operation("rename_table", table, name=new_table.name)] if new_table else None
    elif reader.take("ALTER"):
        reader.take("COLUMN")
        column = reader.name()
        operations = ([Operation("set_default", table, (column,))]
                      if column and (reader.take("SET", "DEFAULT") or reader.take("DROP", "DEFAULT")) else None)
        reader.rest()
    else:
        return None
    return operations if operations is not None and reader.done else None


def _drop_clause(reader: _Reader, table: TableName) -> list[Operation] | None:
    if reader.take("PRIMARY", "KEY"):
        return [Operation("drop_primary_key", table)]
    for keywords, kind in ((("FOREIGN", "KEY"), "drop_foreign_key"), (("INDEX",), "drop_index"),
                           (("KEY",), "drop_index"), (("CHECK",), "drop_constraint"),
                           (("CONSTRAINT",), "drop_constraint")):
        if reader.take(*keywords):
            name = reader.name()
            return [Operation(kind, table, name=name)] if name else None
    if reader.peek() == "PARTITION":
        return None
    reader.take("COLUMN")
    column = reader.name()
    return [Operation("drop_column", table, (column,))] if column else None


def _alter_table(reader: _Reader, change: Change) -> None:
    table = reader.table()
    if table is None:
        change.unsupported.append("The table of this ALTER TABLE could not be read.")
        return
    for clause in _split_clauses(reader.rest()):
        operations = _alter_clause(clause, table, change) if clause else None
        if operations is None:
            text = " ".join(word.text for word in clause[:4])
            change.unsupported.append(f'The ALTER TABLE clause beginning "{text}" is not assessed by the map.')
            change.operations.append(Operation("unsupported_clause", table))
        else:
            change.operations.extend(operations)
            for operation in operations:
                if operation.kind == "add_foreign_key":
                    change.reads.append(operation.details["parent"])


def _index_statement(reader: _Reader, kind: str, change: Change) -> None:
    name = reader.name()
    if reader.take("USING"):
        reader.name()
    if not reader.take("ON"):
        change.unsupported.append("This index statement could not be read.")
        return
    table = reader.table()
    columns = () if kind == "drop_index" else _key_columns(reader.group())
    if table is None or columns is None:
        change.unsupported.append("This index statement uses a form the map does not assess.")
        if table is not None:
            change.operations.append(Operation("unsupported_clause", table))
        return
    change.operations.append(Operation(kind, table, columns, name))
    keywords = _top_level(reader.rest())
    for option in ("ALGORITHM", "LOCK"):
        if option in keywords:
            values = [word for word in keywords[keywords.index(option) + 1:] if word != "="]
            if values:
                setattr(change, option.lower(), values[0])


def _schema_change(words: list[_Word], change: Change) -> None:
    reader = _Reader(words)
    if reader.take("ALTER", "TABLE"):
        _alter_table(reader, change)
        return
    if reader.take("CREATE"):
        for keyword, kind in (("UNIQUE", "add_unique_index"), ("FULLTEXT", "add_fulltext_index"),
                              ("SPATIAL", "add_spatial_index")):
            if reader.take(keyword, "INDEX"):
                _index_statement(reader, kind, change)
                return
        if reader.take("INDEX"):
            _index_statement(reader, "add_index", change)
            return
    elif reader.take("DROP", "INDEX"):
        _index_statement(reader, "drop_index", change)
        return
    elif reader.take("DROP", "TABLE") or reader.take("DROP", "VIEW"):
        kind = "drop_view" if words[1].upper == "VIEW" else "drop_table"
        reader.take("IF", "EXISTS")
        while True:
            table = reader.table()
            if table is None:
                change.unsupported.append("The names in this DROP statement could not all be read.")
                return
            change.operations.append(Operation(kind, table))
            if not reader.take(","):
                return
    elif reader.take("TRUNCATE"):
        reader.take("TABLE")
        table = reader.table()
        if table is not None:
            change.operations.append(Operation("truncate_table", table))
            return
    change.unsupported.append("This kind of schema statement is not assessed by the map.")


def _name_of(table: exp.Table) -> TableName:
    return TableName(table.db or None, table.name)


def _ast_tables(node: exp.Expression) -> list[exp.Table]:
    """Physical table references: CTE names are not tables."""
    ctes = {cte.alias_or_name.lower() for cte in node.find_all(exp.CTE)}
    return [table for table in node.find_all(exp.Table)
            if table.name and (table.db or table.name.lower() not in ctes)]


def _data_change(expr: exp.Expression, change: Change) -> None:
    tables = _ast_tables(expr)
    by_alias = {table.alias_or_name.lower(): table for table in tables}
    modified: list[tuple[str, exp.Table, tuple[str, ...], bool]] = []

    if isinstance(expr, exp.Update):
        assigned: dict[int, tuple[exp.Table, list[str], bool]] = {}
        for assignment in expr.expressions:
            column = assignment.this
            if not isinstance(column, exp.Column):
                change.unsupported.append("An UPDATE assignment could not be read.")
                continue
            if column.table:
                target = by_alias.get(column.table.lower())
                candidates, certain = ([target] if target is not None else []), True
            else:
                joined = [expr.this] + [join.this for join in expr.args.get("joins") or []]
                candidates = [table for table in joined if isinstance(table, exp.Table)]
                certain = len(candidates) == 1
            if not candidates:
                change.unsupported.append(f"The table assigned by column {column.name} could not be established.")
            for table in candidates:
                entry = assigned.setdefault(id(table), (table, [], certain))
                entry[1].append(column.name)
        modified = [("update_rows", table, tuple(columns), certain) for table, columns, certain in assigned.values()]
    elif isinstance(expr, exp.Delete):
        listed = expr.args.get("tables") or []
        targets = ([by_alias.get(table.alias_or_name.lower(), table) for table in listed]
                   if listed else [expr.this] if isinstance(expr.this, exp.Table) else [])
        modified = [("delete_rows", table, (), True) for table in targets]
    elif isinstance(expr, exp.Insert):
        target = expr.this.this if isinstance(expr.this, exp.Schema) else expr.this
        if isinstance(target, exp.Table):
            modified = [("insert_rows", target, (), True)]
            conflict = expr.args.get("conflict")
            if conflict is not None:
                columns = tuple(item.this.name for item in conflict.expressions
                                if isinstance(item.this, exp.Column))
                modified.append(("update_rows", target, columns, True))

    if not modified and not change.unsupported:
        change.unsupported.append("The table this statement changes could not be established.")
    for kind, table, columns, certain in modified:
        change.operations.append(Operation(kind, _name_of(table), columns, details={"certain": certain}))

    written = {_name_of(table) for _, table, _, _ in modified}
    for table in tables:
        name = _name_of(table)
        if name not in written and name not in change.reads:
            # A multi-table DELETE lists aliases beside the real tables.
            if not (isinstance(expr, exp.Delete) and table in (expr.args.get("tables") or [])):
                change.reads.append(name)


def describe_change(facts: StatementFacts) -> Change:
    """The operations of one analysed statement. Never raises for readable input; what
    cannot be established is listed in Change.unsupported."""
    change = Change()
    sql = facts.submitted_sql or facts.raw_sql
    try:
        if facts.statement_type in ("ALTER", "DROP", "TRUNCATE"):
            _schema_change(_words(sql), change)
        elif facts.statement_type == "CREATE":
            words = _words(sql)
            if any(word.upper == "INDEX" for word in words[1:3]):
                _schema_change(words, change)
            else:
                # CREATE TABLE / VIEW ... : nothing existing is altered, only read.
                change.reads = [TableName(*name.split(".", 1)) if "." in name
                                else TableName(None, name) for name in facts.tables]
                change.operations.append(Operation("create_object"))
        elif facts.statement_type in ("UPDATE", "DELETE", "INSERT"):
            _data_change(sqlglot.parse_one(facts.raw_sql, read="mysql"), change)
        elif facts.statement_type == "SELECT":
            expr = sqlglot.parse_one(facts.raw_sql, read="mysql")
            change.reads = list(dict.fromkeys(_name_of(table) for table in _ast_tables(expr)))
        else:
            change.unsupported.append(f"{facts.statement_type} statements are not assessed by the map.")
    except Exception:
        # Nothing about the statement is logged.
        change = Change(unsupported=["The statement could not be read for the map."])
    return change


def read_unreadable(sql: str) -> tuple[str, Change] | None:
    """(statement type, change) for one ALTER TABLE or DROP INDEX that the validator's
    parser could not read, or None when the map must not read it either.

    The clause reader is strict about the clauses it knows but does not check that the
    whole statement is valid MySQL, so the caller has to say so.
    """
    try:
        if has_executable_comment(sql):
            return None  # MySQL would run text the tokenizer drops
        chunks = statement_chunks(sql)
        if chunks is None or sum(any(t.token_type != TokenType.SEMICOLON for t in chunk) for chunk in chunks) != 1:
            return None
        words = _words(sql)
        keywords = [word.upper for word in words]
        if keywords.count("(") != keywords.count(")"):
            return None
        if keywords[:2] == ["ALTER", "TABLE"]:
            statement_type = "ALTER"
        elif keywords[:2] == ["DROP", "INDEX"]:
            statement_type = "DROP"
        else:
            return None
        change = Change()
        _schema_change(words, change)
    except Exception:
        return None
    if all(operation.kind == "unsupported_clause" for operation in change.operations):
        return None
    return statement_type, change
