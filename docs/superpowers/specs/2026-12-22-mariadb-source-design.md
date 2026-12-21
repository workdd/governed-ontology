# MariaDB and MySQL as a source

Status: implemented, 2026-12-22 (this document is the design as built). The graph and its metadata stay where they are (PostgreSQL with AGE, plain
PostgreSQL, or Neo4j with a PostgreSQL metadata database). Only the relational source, `--source` /
`ONTOLOGY_SOURCE_DSN`, gains a second engine.

## What reads the source today

Every read of the source goes through a `psycopg.Connection`. The PostgreSQL-only parts:

| Where | What it does | PostgreSQL-only part |
| --- | --- | --- |
| `introspect.read_tables` | tables, columns, types, comments, primary, foreign and unique keys, SELECT grants | `pg_class`, `pg_attribute`, `pg_constraint`, `pg_index`, `format_type`, `typcategory`, `col_description`, `has_column_privilege`, `aclexplode`, `acldefault`, `pg_roles` |
| `infer.measure` | share of a candidate's distinct values found in the parent key | `count(*) FILTER (WHERE …)`, `"ident"` quoting, `%s` LIMIT |
| `infer.column_samples` (also `describe`) | up to n distinct values of a column | `left(col::text, 40)`, `conn.transaction()` savepoint, `psycopg.Error` |
| `infer.infer` | one savepoint per candidate so a failed query does not end the run | `conn.transaction()`, `psycopg.Error` |
| `loader._source_rows` | the rows of one label | `"ident"` quoting, `cur.description[i].name` |
| `simulate.simulate` | one snapshot for both specs | `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` |
| `cli` (`init`, `grants`, `load`, `impact`, `simulate`, `quickstart`) | open the source | `db.connect`, which also runs `LOAD 'age'` and sets `search_path` |
| `infer.key_compatible`, `cli init --valid-from-column`, `infer.COMPARABLE` | type families and categories | PostgreSQL type names (`integer`, `character varying(n)`, `timestamp …`) and `typcategory` letters |

Nothing else reads the source: `apply`, `audit`, `status`, the API and the MCP server read only the
graph database. `loader.load` itself only calls `_source_rows`.

## Shape of the change

A new module `source.py` with one class per engine:

```python
class SourceDialect:
    name: str                       # "postgres" | "mariadb"
    Error: tuple[type[BaseException], ...]
    def read_tables(self, conn, schema) -> dict[str, Table]
    def measure(self, conn, schema, candidate, sample) -> tuple[int, int]
    def column_samples(self, conn, schema, table, column, n) -> list[str]
    def rows(self, conn, schema, table, columns) -> list[dict]
    def savepoint(self, conn)       # context manager
    def snapshot(self, conn)        # context manager: one read-only, repeatable-read snapshot

def connect(dsn) -> SourceConnection     # picks the engine from the DSN
def dialect_of(conn) -> SourceDialect
```

* `connect` reads the DSN scheme: `mysql://` and `mariadb://` open PyMySQL; anything else is PostgreSQL
  through `db.connect` as today. As built, `source.py` holds `connect`, `is_mariadb`, `errors`, `qi`,
  `snapshot` and `default_schema`, and `mariadb.py` the MariaDB catalog, grants and SQL; the PostgreSQL
  SQL stays where it was, behind an `is_mariadb` branch at each call site. The PostgreSQL path keeps its SQL as it is (moved, not rewritten), so the
  existing tests cover it unchanged.
* The MariaDB connection is a thin wrapper with `execute(sql, params)` returning a cursor
  (`fetchone`, `fetchall`, `description`), `close()` and a context manager, so call sites that pass a
  connection keep their signatures. `dialect_of(conn)` returns the dialect for either kind.
* Call sites change from `conn.execute(<pg sql>)` to `dialect_of(conn).<method>(conn, …)` and from
  `except psycopg.Error` to `except dialect.Error`. `infer`, `loader`, `describe`, `simulate` and the
  CLI commands that take `--source` are touched; nothing on the graph side is.
* `Table`, `ForeignKey`, `draft_spec`, `find_candidates`, naming rules, `carry`, `impact` and the spec
  format do not change: they work on `Table` objects, whatever read them.

The graph-side `dialect.py` (AGE against plain PostgreSQL) is a different axis and stays as it is.

## Driver

PyMySQL (MIT, pure Python, MySQL and MariaDB, no C client library). The MariaDB Connector/Python needs
MariaDB Connector/C installed on the host and is LGPL; mysqlclient needs `libmysqlclient`. A pure-Python
driver keeps the Docker image, Windows CI and `pip install` free of system packages; source reads are
one `SELECT` per label, so driver speed is not the bottleneck.

Optional extra: `governed-ontology[mariadb]` = `["PyMySQL>=1.1"]`, with `[mysql]` as an alias. Without
it, a `mysql://` DSN fails at once with "pip install governed-ontology[mariadb]". The Docker image
installs the extra.

DSN: `mysql://user:password@host:3306/database` or `mariadb://…`, with `?ssl=true` / `ssl_ca=` /
`charset=` query options passed through. The password may come from `MYSQL_PWD` as the `mysql` client
does, so it stays out of process lists.

## Schema and database

MariaDB's database is PostgreSQL's schema: `information_schema.TABLE_SCHEMA` is the database name.
`--schema` names the database. When `--schema` is left at its default and the DSN names a database,
that database is used. The multi-schema work (several `--schema` values in one spec) applies as is:
each schema is a MariaDB database on the same server.

## Catalog queries

All from `information_schema`, which every login can read for the objects it has a privilege on:

| Need | Query |
| --- | --- |
| Tables | `TABLES` with `TABLE_TYPE = 'BASE TABLE'` |
| Columns, types, comments | `COLUMNS` (`COLUMN_NAME`, `DATA_TYPE`, `COLUMN_TYPE`, `COLUMN_COMMENT`, `ORDINAL_POSITION`). It lists only columns the login can read, like `has_column_privilege` today |
| Primary and foreign keys | `KEY_COLUMN_USAGE` alone (`CONSTRAINT_NAME = 'PRIMARY'`, or `REFERENCED_TABLE_NAME` set). Measured on MariaDB 11.4: `TABLE_CONSTRAINTS` is empty for a login with only `SELECT`, so it cannot be joined. A foreign key into another database keeps that database's name, as on PostgreSQL |
| Unique keys | `STATISTICS` with `NON_UNIQUE = 0`, `INDEX_NAME <> 'PRIMARY'`, ordered by `SEQ_IN_INDEX`; prefix indexes (`SUB_PART IS NOT NULL`) are skipped like PostgreSQL's expression indexes |

Foreign keys are ordered by their first column's position, as today, so a link table's first key is
still its `from` end.

## Grants and readers

Measured on MariaDB 11.4 (container on the A6000 host, 2026-12-22):

* `information_schema.TABLE_PRIVILEGES`, `SCHEMA_PRIVILEGES` and `COLUMN_PRIVILEGES` show **only the
  login's own grants**, even after the login is given SELECT on the `mysql` grant tables.
* `mysql.tables_priv`, `mysql.db` and `mysql.columns_priv` show every grant once the login has SELECT on
  them.
* A role's grantee is `'analyst'@''`; a user's is `'alice'@'%'`.

So readers come from the `mysql` grant tables:

| Grant | Readers |
| --- | --- |
| `mysql.tables_priv` with `Select` in `Table_priv` | readers of that table |
| `mysql.db` with `Select_priv = 'Y'` for the database | readers of every table in it (a database-wide grant) |
| `mysql.columns_priv` with `Select` | column-only readers, reported as a warning as today |
| Global `SELECT` (`mysql.global_priv`) | not listed: an administrator, like a PostgreSQL superuser, who does not appear in `relacl` either |

A reader's name is the user or role name without the host: `'alice'@'%'` and `'alice'@'10.%'` are both
`alice`, because graph readers are PostgreSQL roles, which have no host. The login that reads the source
is left out, as PostgreSQL leaves out the table owner: it is the loader, not a reader. Readers must exist
as roles in the graph database, as they must today when the source is a separate PostgreSQL.

If the login cannot read the `mysql` grant tables, `read_tables` falls back to `information_schema`
(its own grants only) and warns once: "readers are incomplete: grant SELECT on mysql.tables_priv,
mysql.db and mysql.columns_priv to <login>". `grants` and the narrowing check in `load` treat that case as
unknown, not as "every reader lost access", so a login without those grants never revokes anything.

## Types

`Table.column_types` keeps PostgreSQL-style names and category letters, so `key_compatible`, the
`valid_from` check and the type text in LLM prompts work unchanged:

| MariaDB / MySQL `COLUMN_TYPE` | Stored as | Category |
| --- | --- | --- |
| `tinyint(1)`, `bool` | `boolean` | `B` |
| `tinyint`, `smallint` | `smallint` | `N` |
| `mediumint`, `int` | `integer` | `N` |
| `bigint`, `int unsigned`, `bigint unsigned` | `bigint` (`numeric` for `bigint unsigned`) | `N` |
| `decimal(p,s)` | `numeric(p,s)` | `N` |
| `float`, `double` | `real`, `double precision` | `N` |
| `char(n)` | `character(n)` | `S` |
| `varchar(n)` | `character varying(n)` | `S` |
| `tinytext` … `longtext`, `enum`, `set` | `text` | `S` |
| `json` (MariaDB: `longtext` with a check) | `json` | `U` (not compared) |
| `date` | `date` | `D` |
| `datetime`, `timestamp` | `timestamp without time zone` | `D` |
| `time`, `year` | `time without time zone`, `smallint` | `D`, `N` |
| `uuid` (MariaDB 10.7+) | `uuid` | `U` |
| `binary`, `varbinary`, `blob`, `bit`, geometry | `bytea` | `X` (not compared) |

`bigint unsigned` maps to `numeric` so a key above 2^63 is never compared with a signed `bigint`; values
are Python `int` either way, so graph keys stay exact. `decimal` keeps `numeric`, which `key_compatible`
already refuses as a key. With PR #172 `character(n)` and `character varying` share a family, which
matters more on MariaDB, where `CHAR` columns are common.

Values: PyMySQL returns `int`, `Decimal`, `float`, `str`, `bytes`, `datetime`, `date`, `timedelta`.
`db.to_agtype_value` already handles all but `bytes` and `timedelta`, which become `str(v)` as they
do from PostgreSQL today (changing that would change existing graph keys, so it is left alone). MariaDB `DATETIME` and `TIMESTAMP` come back naive; the loader already reads a naive
`valid_from` as UTC. The session sets `time_zone = '+00:00'` so `TIMESTAMP` columns read as UTC.

## Character set

The session runs `SET NAMES utf8mb4` (PyMySQL `charset="utf8mb4"`), so 4-byte characters are not
mangled whatever the server default is. Tables in `latin1` or `euckr` are converted to UTF-8 by the
server on read.

## Case and comparison rules

* **Identifiers**: quoted with backticks (` `` ` doubled inside). Table names are case-sensitive on
  Linux (`lower_case_table_names = 0`) and not on Windows or macOS servers; names are used exactly as
  `information_schema` returns them, so both work. Column names are case-insensitive in MariaDB; the
  spec keeps the catalog's spelling.
* **Values**: the default collations (`utf8mb4_general_ci`, `utf8mb4_uca1400_ai_ci`) compare
  case-insensitively, accent-insensitively and ignore trailing spaces, while graph keys are exact strings.
  A child value `abc` would count as found in a parent key `ABC` but load as a dangling edge. `measure`
  therefore compares string keys exactly: `p.k = s.v AND BINARY p.k = BINARY s.v` (the first term keeps
  the index, the second decides). The distinct sample uses `DISTINCT BINARY col` for the same reason.
* `measure` replaces `count(*) FILTER (WHERE x)` with `SUM(CASE WHEN x THEN 1 ELSE 0 END)`, and
  `left(col::text, 40)` with `LEFT(CAST(col AS CHAR), 40)`.

## Snapshot

`simulate` reads both specs from one snapshot: on MariaDB,
`SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` then `START TRANSACTION WITH
CONSISTENT SNAPSHOT`. `load` reads label by label as today; on InnoDB each `SELECT` is consistent on its
own, and `load` does not promise more on PostgreSQL either.

## Tests

* Unit: type mapping, grantee parsing (`'a'@'%'` → `a`, roles), DSN detection, quoting.
* Integration (`@pytest.mark.integration`, skipped without Docker): a `mariadb:11.4` container with the
  shop source translated to MariaDB, a role, a user with a database-wide grant and one with column grants.
  It checks `init` drafts the same labels as on PostgreSQL, readers match the grants, `--infer --naming`
  finds a relation with a case-different decoy that the binary comparison rejects, `load` writes the
  graph into AGE, `grants` reports drift, and a login without the `mysql` grant tables gets the warning.
* CI: the `test` job pulls `mariadb:11.4` like the other images; a `mysql:8.4` run of the same tests in a
  matrix only if it stays under a minute, otherwise MySQL is documented as "same driver, not run in CI".

## Out of scope

* Writing to MariaDB: the graph and metadata stay in PostgreSQL or Neo4j.
* MariaDB system-versioned tables as `valid_from`: possible later, not needed to read rows.
* Row-level security in the source: MariaDB has none, so nothing to carry over.

## Order of work

1. Wait for PR #172 (char keys) and the multi-schema PR to merge; branch from `origin/main`.
2. `source.py` with the PostgreSQL dialect only, call sites moved over; the existing tests pass unchanged.
3. The MariaDB dialect, extra, unit tests, integration tests on A6000, CI service.
4. README, README.ko, README.zh-CN, guide: the source table.
5. Release; then measure the private MariaDB dataset.
