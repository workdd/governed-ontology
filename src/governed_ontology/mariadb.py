"""MariaDB and MySQL as a source, through PyMySQL (``pip install governed-ontology[mariadb]``).

The graph stays in PostgreSQL or Neo4j; only ``--source`` may be a ``mysql://`` or ``mariadb://`` DSN.
A MariaDB database plays the part of a PostgreSQL schema. What differs from PostgreSQL:

* the catalog is ``information_schema``; types are stored under their PostgreSQL names so type
  families, ``valid_from`` and prompts work unchanged (:func:`pg_type`);
* readers come from the ``mysql`` grant tables, because ``information_schema``'s privilege views show
  only the login's own grants. A grantee's host is dropped (``'alice'@'%'`` is ``alice``): graph readers
  are PostgreSQL roles, which have no host. Global privileges are not listed, as a PostgreSQL superuser
  is not, and the login itself is left out, as a PostgreSQL table owner is;
* string comparisons in the default collations ignore case, accents and trailing spaces, while graph keys
  are exact, so value checks compare with ``BINARY``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

SCHEMES = ("mysql", "mariadb")


def is_dsn(dsn: str) -> bool:
    return bool(dsn) and dsn.split("://", 1)[0].split("+", 1)[0].lower() in SCHEMES and "://" in dsn


def qi(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _driver():
    try:
        import pymysql
    except ImportError as e:  # pragma: no cover - depends on the install
        raise RuntimeError("a mysql:// or mariadb:// source needs PyMySQL: pip install 'governed-ontology[mariadb]'") from e
    return pymysql


def errors() -> tuple[type[BaseException], ...]:
    try:
        import pymysql
    except ImportError:  # pragma: no cover
        return ()
    return (pymysql.Error,)


def parse_dsn(dsn: str) -> dict[str, Any]:
    """Connection arguments from mysql://user:password@host:port/database?option=value.

    Options: ssl=true, ssl_ca, ssl_cert, ssl_key, connect_timeout, unix_socket. Without a password in the
    DSN, MYSQL_PWD is used, as the mysql client does, so the password can stay out of the process list.
    """
    u = urlsplit(dsn)
    kw: dict[str, Any] = {"host": u.hostname or "localhost", "port": u.port or 3306}
    if u.username:
        kw["user"] = unquote(u.username)
    if u.password is not None:
        kw["password"] = unquote(u.password)
    elif os.environ.get("MYSQL_PWD"):
        kw["password"] = os.environ["MYSQL_PWD"]
    db = unquote(u.path.lstrip("/"))
    if db:
        kw["database"] = db
    for k, v in parse_qs(u.query).items():
        val = v[-1]
        if k in ("ssl_ca", "ssl_cert", "ssl_key"):
            kw.setdefault("ssl", {})[k[4:]] = val
        elif k == "ssl":
            # encrypted without checking the server's certificate, as libpq's sslmode=require; ssl_ca= checks it
            if val.lower() in ("1", "true", "yes", "required"):
                kw.setdefault("ssl", {}).setdefault("verify_mode", "none")
        elif k == "connect_timeout":
            kw[k] = int(val)
        elif k == "unix_socket":
            kw[k] = val
    if "ca" in kw.get("ssl", {}):
        kw["ssl"].pop("verify_mode", None)  # a CA given: verify the server against it
    return kw


class Cursor:
    """The part of a psycopg cursor the source readers use."""

    def __init__(self, cur):
        self._cur = cur

    @property
    def description(self):
        return [_Col(d[0]) for d in self._cur.description or []]

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return list(self._cur.fetchall())

    def __iter__(self):
        return iter(self._cur.fetchall())


class _Col:
    type_code = None  # no PostgreSQL type oid: MariaDB already returns char(n) without its padding

    def __init__(self, name: str):
        self.name = name


class Connection:
    """A MariaDB or MySQL source connection with the psycopg calls the source readers make."""

    dialect = "mariadb"

    def __init__(self, raw, database: str | None):
        self.raw = raw
        self.database = database
        self.notes: list[str] = []  # warnings from reading the catalog, shown once by the CLI

    def execute(self, sql: str, params: Any = None) -> Cursor:
        cur = self.raw.cursor()
        cur.execute(sql, params)
        return Cursor(cur)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """A savepoint inside an open transaction, else nothing: the source is only read."""
        if self.raw.get_autocommit():
            yield
            return
        name = "go_sp"
        self.raw.cursor().execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self.raw.cursor().execute(f"ROLLBACK TO SAVEPOINT {name}")
            raise
        self.raw.cursor().execute(f"RELEASE SAVEPOINT {name}")

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """One read-only, repeatable-read snapshot for every read inside."""
        cur = self.raw.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        self.raw.autocommit(False)
        try:
            yield
        finally:
            self.raw.rollback()
            self.raw.autocommit(True)

    def close(self) -> None:
        self.raw.close()

    def __enter__(self) -> Connection:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def connect(dsn: str, connect_timeout: int | None = None) -> Connection:
    pymysql = _driver()
    kw = parse_dsn(dsn)
    if connect_timeout:
        kw["connect_timeout"] = connect_timeout
    raw = pymysql.connect(charset="utf8mb4", autocommit=True, init_command="SET time_zone = '+00:00'", **kw)
    return Connection(raw, kw.get("database"))


# --- types -----------------------------------------------------------------------------------------

def pg_type(column_type: str, data_type: str) -> tuple[str, str]:
    """(PostgreSQL type name, PostgreSQL type category) for a MariaDB/MySQL COLUMN_TYPE."""
    ct, dt = column_type.lower().strip(), data_type.lower().strip()
    unsigned = "unsigned" in ct
    size = re.search(r"\(([^)]*)\)", ct)
    args = size.group(1) if size else ""
    if dt in ("tinyint", "bool", "boolean") and (ct.startswith("tinyint(1)") or dt != "tinyint"):
        return "boolean", "B"
    if dt in ("tinyint", "smallint"):
        return ("integer" if unsigned and dt == "smallint" else "smallint"), "N"
    if dt in ("mediumint", "int", "integer"):
        return ("bigint" if unsigned and dt != "mediumint" else "integer"), "N"
    if dt == "bigint":
        return ("numeric(20,0)" if unsigned else "bigint"), "N"
    if dt in ("decimal", "numeric", "dec", "fixed"):
        return (f"numeric({args})" if args else "numeric"), "N"
    if dt == "float":
        return "real", "N"
    if dt in ("double", "real", "double precision"):
        return "double precision", "N"
    if dt == "year":
        return "smallint", "N"
    if dt == "char":
        return (f"character({args})" if args else "character(1)"), "S"
    if dt == "varchar":
        return (f"character varying({args})" if args else "character varying"), "S"
    if dt in ("tinytext", "text", "mediumtext", "longtext", "enum", "set"):
        return "text", "S"
    if dt == "json":
        return "json", "U"  # as PostgreSQL's json: no type family, so only json matches json
    if dt == "uuid":
        return "uuid", "U"
    if dt == "date":
        return "date", "D"
    if dt in ("datetime", "timestamp"):
        return "timestamp without time zone", "D"
    if dt == "time":
        return "time without time zone", "D"
    return "bytea", "X"  # binary, blob, bit, geometry, inet6 and anything newer: not compared


# --- catalog ---------------------------------------------------------------------------------------

def grantee_name(grantee: str) -> str:
    """'alice'@'%' -> alice; a role 'analyst'@'' -> analyst; a bare name stays."""
    m = re.match(r"^'((?:[^']|'')*)'@'.*'$", grantee.strip())
    return m.group(1).replace("''", "'") if m else grantee.strip().strip("`'\"")


def read_tables(conn: Connection, schema: str, warnings: list[str] | None = None) -> dict[str, Any]:
    from .introspect import ForeignKey, Table

    tables: dict[str, Table] = {}
    for (name,) in conn.execute(
            "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' "
            "ORDER BY BINARY TABLE_NAME", (schema,)).fetchall():
        tables[name] = Table(name=name, columns=[], primary_key=[])

    for table, col, ctype, dtype, comment in conn.execute(
            "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, DATA_TYPE, COLUMN_COMMENT FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = %s ORDER BY BINARY TABLE_NAME, ORDINAL_POSITION", (schema,)).fetchall():
        t = tables.get(table)
        if t:
            t.columns.append(col)
            t.column_types[col] = pg_type(ctype, dtype)
            if comment:
                t.comments[col] = comment

    # primary and foreign keys; foreign keys in the order of their first column, as on PostgreSQL
    pos = {(t.name, c): i for t in tables.values() for i, c in enumerate(t.columns)}
    fks: dict[tuple[str, str], dict[str, Any]] = {}
    # KEY_COLUMN_USAGE alone: MariaDB shows TABLE_CONSTRAINTS only to logins with more than SELECT
    for cname, table, col, rschema, rtable, rcol in conn.execute(
            "SELECT CONSTRAINT_NAME, TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_SCHEMA, REFERENCED_TABLE_NAME, "
            "REFERENCED_COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA = %s "
            "AND (CONSTRAINT_NAME = 'PRIMARY' OR REFERENCED_TABLE_NAME IS NOT NULL) "
            "ORDER BY BINARY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION", (schema,)).fetchall():
        ctype = "PRIMARY KEY" if cname == "PRIMARY" and rtable is None else "FOREIGN KEY"
        t = tables.get(table)
        if t is None:
            continue
        if ctype == "PRIMARY KEY":
            t.primary_key.append(col)
        else:
            f = fks.setdefault((table, cname), {"cols": [], "ref": rtable if rschema == schema else f"{rschema}.{rtable}",
                                                 "rcols": []})
            f["cols"].append(col)
            f["rcols"].append(rcol)
    for (table, cname), f in sorted(fks.items(), key=lambda kv: (kv[0][0], pos.get((kv[0][0], kv[1]["cols"][0]), 0),
                                                                kv[0][1])):
        tables[table].foreign_keys.append(ForeignKey(cname, f["cols"], f["ref"], f["rcols"]))

    uniq: dict[tuple[str, str], list[str]] = {}
    skip: set[tuple[str, str]] = set()
    for table, index, col, sub in conn.execute(
            "SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME, SUB_PART FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = %s AND NON_UNIQUE = 0 AND INDEX_NAME <> 'PRIMARY' "
            "ORDER BY BINARY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX", (schema,)).fetchall():
        if sub is not None or col is None:  # a prefix or expression index does not identify a row by its columns
            skip.add((table, index))
        uniq.setdefault((table, index), []).append(col)
    for (table, index), cols in sorted(uniq.items(), key=lambda kv: (kv[0][0], kv[1])):
        t = tables.get(table)
        if t and (table, index) not in skip and cols not in t.unique_keys and all(c in t.columns for c in cols):
            t.unique_keys.append(cols)

    readers, col_readers, complete = _grants(conn, schema)
    if not complete and warnings is not None:
        login = conn.execute("SELECT CURRENT_USER()").fetchone()[0]
        warnings.append(f"readers are incomplete: grant SELECT on mysql.tables_priv, mysql.db and mysql.columns_priv "
                        f"to {login}, so other logins' grants can be read")
    for t in tables.values():
        t.readers_known = complete
        t.readers = sorted(readers.get(t.name, set()) | readers.get("", set()))
        for role, cols in sorted(col_readers.get(t.name, {}).items()):
            if role not in t.readers:
                t.column_only_readers[role] = [c for c in t.columns if c in cols]
    return tables


def _grants(conn: Connection, schema: str) -> tuple[dict[str, set[str]], dict[str, dict[str, set[str]]], bool]:
    """table -> readers ("" for the whole database), table -> role -> columns, and whether every grant was seen."""
    login = grantee_name("'" + conn.execute("SELECT CURRENT_USER()").fetchone()[0].replace("@", "'@'", 1) + "'")
    readers: dict[str, set[str]] = {}
    cols: dict[str, dict[str, set[str]]] = {}
    try:
        with conn.transaction():
            db_rows = conn.execute("SELECT User FROM mysql.db WHERE Db = %s AND Select_priv = 'Y'", (schema,)).fetchall()
            tab_rows = conn.execute("SELECT Table_name, User FROM mysql.tables_priv WHERE Db = %s "
                                    "AND FIND_IN_SET('Select', Table_priv) > 0", (schema,)).fetchall()
            col_rows = conn.execute("SELECT Table_name, User, Column_name FROM mysql.columns_priv WHERE Db = %s "
                                    "AND FIND_IN_SET('Select', Column_priv) > 0", (schema,)).fetchall()
        complete = True
    except errors():
        complete = False
        db_rows = [(grantee_name(g),) for (g,) in conn.execute(
            "SELECT GRANTEE FROM information_schema.SCHEMA_PRIVILEGES WHERE TABLE_SCHEMA = %s "
            "AND PRIVILEGE_TYPE = 'SELECT'", (schema,)).fetchall()]
        tab_rows = [(t, grantee_name(g)) for t, g in conn.execute(
            "SELECT TABLE_NAME, GRANTEE FROM information_schema.TABLE_PRIVILEGES WHERE TABLE_SCHEMA = %s "
            "AND PRIVILEGE_TYPE = 'SELECT'", (schema,)).fetchall()]
        col_rows = [(t, grantee_name(g), c) for t, g, c in conn.execute(
            "SELECT TABLE_NAME, GRANTEE, COLUMN_NAME FROM information_schema.COLUMN_PRIVILEGES WHERE TABLE_SCHEMA = %s "
            "AND PRIVILEGE_TYPE = 'SELECT'", (schema,)).fetchall()]
    for (user,) in db_rows:
        if user and user != login:
            readers.setdefault("", set()).add(user)
    for table, user in tab_rows:
        if user and user != login:
            readers.setdefault(table, set()).add(user)
    for table, user, col in col_rows:
        if user and user != login:
            cols.setdefault(table, {}).setdefault(user, set()).add(col)
    return readers, cols, complete


# --- values ----------------------------------------------------------------------------------------

def measure_sql(child_from: str, columns: list[str], parent_from: str, parent_columns: list[str],
                string_cols: list[bool], text_cols: list[bool] | None = None) -> str:
    """Distinct child values, and how many of them a parent row has, compared exactly (BINARY for strings).

    A child column marked in ``text_cols`` skips empty and whitespace-only values, as it skips NULL.
    """
    sel = ", ".join(f"{qi(c)} AS v{i}" for i, c in enumerate(columns))
    text_cols = text_cols or [False] * len(columns)
    notnull = " AND ".join(f"{qi(c)} IS NOT NULL" + (f" AND {qi(c)} REGEXP '[^[:space:]]'" if t else "")
                           for c, t in zip(columns, text_cols))
    match = " AND ".join(
        f"p.{qi(k)} = s.v{i}" + (f" AND BINARY p.{qi(k)} = BINARY s.v{i}" if string_cols[i] else "")
        for i, k in enumerate(parent_columns))
    group = ", ".join(f"BINARY {qi(c)}" if s else qi(c) for c, s in zip(columns, string_cols))
    # EXISTS in a WHERE clause can run as a semi-join; inside SUM(CASE ...) it ran once per value
    return (f"WITH s AS (SELECT {sel} FROM {child_from} WHERE {notnull} GROUP BY {group} LIMIT %s) "
            f"SELECT (SELECT COUNT(*) FROM s), (SELECT COUNT(*) FROM s WHERE EXISTS (SELECT 1 FROM {parent_from} p "
            f"WHERE {match}))")


def samples_sql(schema: str, table: str, column: str) -> str:
    return (f"SELECT DISTINCT LEFT(CAST({qi(column)} AS CHAR), 40) FROM {qi(schema)}.{qi(table)} "
            f"WHERE {qi(column)} IS NOT NULL LIMIT %s")
