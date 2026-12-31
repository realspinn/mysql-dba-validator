# Change Consequence Map

Open it from a reviewed statement. It lists what the change could affect, what supports
each point, and what was not established. It never changes a risk score, and the
submitted SQL is never sent to MySQL.

## Two modes

- **SQL text only.** States what follows from the statement and the MySQL manual. No
  version claims and no statement about which objects exist.
- **With a database.** When you have connected and chosen a database, building the map
  also reads metadata. Nothing is read until you open or rebuild a map.

Lock and workload observations are read only when you tick the box.

## The page

The statement and four counts come first: consequences that can stop the statement, can
break something, change data, and points not established. Three views follow.

- **Map**: the objects, read left to right from what the named objects rely on to what
  depends on them. Solid lines are confirmed links, dashed lines possible ones. Choosing
  an object or a link shows its evidence beside the drawing. With nothing chosen, that
  panel lists what to check first.
- **List**: the same objects, links and consequences as text.
- **Not established**: every gap, why it matters and how to close it.

## Reading the labels

Each consequence carries two separate labels.

- **Link**: whether the relationship is confirmed by metadata, only possible (a name
  appears in stored code), or follows from the statement alone.
- **Effect**: documented MySQL behaviour, something that may happen, or something
  observed when the map was built.

A confirmed link does not mean the effect will happen, and no listed consequence does
not mean the change is safe.

## What is read

All queries are fixed text in `backend/dependencies.py`. Names taken from the statement
are bound as values. The session must be confirmed read only, or nothing past that check
is sent. Only MySQL 8.0 and 8.4 are inspected; on any other server only the version is
read.

| Source | Used for | When an empty result means "not found" |
| --- | --- | --- |
| `SHOW GRANTS` | Deciding what an empty result can mean. The text is never returned or logged | n/a |
| `information_schema.TABLES`, `COLUMNS`, `STATISTICS` | The named tables, their columns and indexes | The login has `SELECT` on the table |
| `KEY_COLUMN_USAGE`, `REFERENTIAL_CONSTRAINTS` | Foreign keys declared on the table | A privilege on the table |
| The same, searched by referenced table | Foreign keys from any schema that reference it | Global `SELECT` |
| `VIEW_TABLE_USAGE`, `VIEWS` | Views over the table and whether they name a column | Global `SELECT` and global `SHOW VIEW` |
| `TRIGGERS` | Triggers on the table | `TRIGGER` on the table |
| `TRIGGERS`, `ROUTINES`, `EVENTS` in the selected schema | Stored code that names the table | Never. Text matching cannot prove absence |
| `CHECK_CONSTRAINTS` | Check constraints that name a column | Not reported as "not found" |
| `performance_schema` metadata locks, lock waits, index I/O, statement digests | Observations, only on request | A moment or a sample; never "no workload" |

A login whose grants include a `REVOKE`, a line the parser does not understand, or only
a wildcard or role grant gets "incomplete" rather than "not found".

Objects in other schemas that the login can see (referencing foreign keys and views) are
listed by name, with the key's columns and actions. View, trigger, routine and event
definitions are searched inside MySQL and are never returned.

Limits: 5 target tables, 20 tables, 50 rows per source, 3 levels of cascades or views of
views, 10 seconds. Reaching a limit is reported as a gap.

## Routes

- `POST /api/consequence-map` (local). Body: `sql`, `statement` (1 based), and
  optionally `host`, `port`, `username`, `password`, `database`, `include_workload`.
- `POST /company/targets/{id}/consequence-map` (connector). `database` is required and
  must have been discovered. The same session, approval, DNS, IP, TLS and read only
  gates as validation apply.

The static-only mode does not serve either.

## Tested on

- Unit tests with a scripted server: `tests/test_consequence_map.py`.
- `tests_mysql/live_consequence_checks.py` against disposable MySQL 8.0.45 and 8.4.13 on
  Windows: visibility with different privileges, cycles, cascades, metadata locks and the
  stated DDL behaviour. It is run by hand and is not part of CI.

The connector route has been tested with a scripted server only, not against a real
company target. MariaDB is not supported.

## Limitations

- One statement at a time. Earlier statements in the script are not applied, and after
  `USE` no database is read.
- Not mapped: `RENAME TABLE`, `REPLACE`, `DROP PARTITION`, `DROP DATABASE`,
  `DROP TRIGGER`, table names that are not plain identifiers, and anything the parser
  cannot read. These say "not mapped" or list a gap.
- The review cannot read some statements, for example `DROP COLUMN` with `ADD INDEX`, or
  `DROP INDEX i ON db.t`. For a single `ALTER TABLE` or `DROP INDEX` without executable
  comments, the map reads the clauses itself, marks the result partial and says that
  whether MySQL accepts the statement was not checked. The review's result is unchanged.
- A statement that names a view is not followed to the base tables; the map says so.
- A column name that is not a plain identifier is not searched for in stored code, views
  or check constraints; the map says so.
- When one `ALTER TABLE` makes several changes, no algorithm is claimed for the
  statement unless one part needs a table copy.
- Application code, ORM mappings, jobs, replication consumers and row data are not
  inspected. Replication lag is not predicted.
- The manual describes in-place length changes for `VARCHAR` only. For `VARBINARY` the map
  says "depends" and reports what was measured on the test servers: growth that keeps the
  same number of length bytes ran in place, other changes needed a table copy.
- `REAL` and other type synonyms that depend on `sql_mode` are not compared.
- Algorithm statements are "eligible for", not a promise. Table layout, row versions and
  server settings can change what MySQL does.
- Table row counts and sizes from `information_schema` can be cached.
- Observations describe the moment or period they cover. A lock seen now does not show
  what will block later.
- Comparing two alternative statements side by side is not implemented.

## Parser behaviour

The review parser used to list the names in `DROP INDEX`, `DROP FOREIGN KEY` and
`DROP CONSTRAINT` as tables. This is fixed. For those statements the review's table list is
now correct and its "Scope" dimension can drop from medium to low. Risk scores and risk
levels did not change in the compared statements. `ADD FULLTEXT INDEX` is still read as
`ADD COLUMN` by the review parser; the map reads it correctly.
