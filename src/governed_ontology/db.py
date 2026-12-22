"""Connection helpers for PostgreSQL + Apache AGE."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg

from .sqltext import qi, ql


def connect(dsn: str, autocommit: bool = True, connect_timeout: int | None = None) -> psycopg.Connection:
    kw = {"connect_timeout": connect_timeout} if connect_timeout else {}
    conn = psycopg.connect(dsn, autocommit=autocommit, **kw)
    prepare(conn)
    return conn


def prepare(conn: psycopg.Connection) -> None:
    """Load AGE where allowed and put ag_catalog on the search path."""
    try:
        with conn.transaction():
            conn.execute("LOAD 'age'")
    except psycopg.Error:
        pass  # non-superusers cannot LOAD; AGE then loads on first use of its functions
    conn.execute('SET search_path = ag_catalog, "$user", public')


def ensure_graph(conn: psycopg.Connection, graph: str) -> None:
    exists = conn.execute("SELECT 1 FROM ag_catalog.ag_graph WHERE name = %s", (graph,)).fetchone()
    if not exists:
        conn.execute("SELECT ag_catalog.create_graph(%s)", (graph,))


def ensure_label(conn: psycopg.Connection, graph: str, label: str, edge: bool) -> None:
    row = conn.execute(
        "SELECT l.kind FROM ag_catalog.ag_label l JOIN ag_catalog.ag_graph g ON g.graphid = l.graph "
        "WHERE g.name = %s AND l.name = %s",
        (graph, label),
    ).fetchone()
    if row:
        if (row[0] == "e") != edge:
            raise ValueError(f"label {label} already exists in {graph} with a different kind")
        return
    fn = "create_elabel" if edge else "create_vlabel"
    conn.execute(f"SELECT ag_catalog.{fn}(%s, %s)", (graph, label))


def rename_label(conn: psycopg.Connection, graph: str, old: str, new: str, edge: bool) -> bool:
    """Rename label old to new in place, keeping its rows, ids, history and policies.

    Does nothing when old does not exist or new already does, so a spec that keeps
    `renamed_from` can be applied again. Besides the catalog name and the table, the id
    column's default names the label, so it is set again for the new name.
    """
    rows = {name: (kind, seq) for name, kind, seq in conn.execute(
        "SELECT l.name, l.kind::text, l.seq_name::text FROM ag_catalog.ag_label l "
        "JOIN ag_catalog.ag_graph g ON g.graphid = l.graph WHERE g.name = %s AND l.name IN (%s, %s)",
        (graph, old, new))}
    if old not in rows:
        return False  # renamed already, or never there
    if new in rows:
        # both exist: renaming would leave old retired and reopen new's own history, which is
        # not what a rename says. Make the user choose.
        raise ValueError(f"{graph} has both {old} and {new}: drop renamed_from from {new}, "
                         f"or give the label a name {graph} has not used")
    kind, seq = rows[old]
    if (kind == "e") != edge:
        raise ValueError(f"label {old} in {graph} is not an {'edge' if edge else 'vertex'} label, cannot rename it to {new}")
    conn.execute("UPDATE ag_catalog.ag_label l SET name = %s FROM ag_catalog.ag_graph g "
                 "WHERE g.graphid = l.graph AND g.name = %s AND l.name = %s", (new, graph, old))
    conn.execute(f"ALTER TABLE {qi(graph)}.{qi(old)} RENAME TO {qi(new)}")
    conn.execute(
        f"ALTER TABLE {qi(graph)}.{qi(new)} ALTER COLUMN id SET DEFAULT ag_catalog._graphid("
        f"(ag_catalog._label_id({ql(graph)}::name, {ql(new)}::name))::integer, "
        f"nextval({ql(qi(graph) + '.' + qi(seq))}::regclass))")
    return True


def ensure_indexes(conn: psycopg.Connection, graph: str, label: str, edge: bool) -> list[str]:
    """Index the columns the access policy looks up: id, and for an edge start_id and end_id.

    A column that already leads a single-column index is skipped. Returns the columns indexed now.
    """

    table = f"{qi(graph)}.{qi(label)}"
    have = {r[0] for r in conn.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
        "WHERE i.indrelid = %s::regclass AND i.indnatts = 1", (table,))}
    made = []
    for col in ("id", "start_id", "end_id") if edge else ("id",):
        if col not in have:
            conn.execute(f"CREATE INDEX ON {table} ({col})")
            made.append(col)
    return made


def cypher(conn: psycopg.Connection, graph: str, query: str, columns: list[str]) -> list[tuple]:
    return conn.execute(cypher_sql(graph, query, columns)).fetchall()


def cypher_sql(graph: str, query: str, columns: list[str]) -> str:
    if "$$" in query:
        raise ValueError("query must not contain $$")
    cols = ", ".join(f"{qi(c)} ag_catalog.agtype" for c in columns)
    return f"SELECT * FROM ag_catalog.cypher({ql(graph)}, $$ {query} $$) AS ({cols})"


def to_agtype_value(v: Any) -> Any:
    """Normalize a source value so it round-trips through agtype as JSON."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else str(v)
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): to_agtype_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_agtype_value(x) for x in v]
    return str(v)


def dumps(props: dict[str, Any]) -> str:
    return json.dumps(props, ensure_ascii=False, sort_keys=True)


def loads(text: str) -> dict[str, Any]:
    return json.loads(text)


@contextmanager
def as_role(conn: psycopg.Connection, role: str, as_of: str | None = None,
            known_at: str | None = None) -> Iterator[None]:
    """Act as a role inside the current transaction; every setting ends with it.

    as_of is valid time (what was true then); known_at is transaction time (what the
    graph held then, before later loads).
    """
    if conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE and conn.autocommit:
        raise RuntimeError("as_role must run inside a transaction")
    prev_role, prev_as_of, prev_known_at = conn.execute(
        "SELECT CASE WHEN current_user = session_user THEN NULL ELSE current_user::text END, "
        "current_setting('governed_ontology.as_of', true), current_setting('governed_ontology.known_at', true)"
    ).fetchone()
    conn.execute(f"SET LOCAL ROLE {qi(role)}")
    if as_of:
        conn.execute("SELECT set_config('governed_ontology.as_of', %s, true)", (as_of,))
    if known_at:
        conn.execute("SELECT set_config('governed_ontology.known_at', %s, true)", (known_at,))
    yield
    # Releasing a savepoint keeps SET LOCAL until the outer transaction ends: put the
    # role and settings back, so code after this block does not run as the role.
    conn.execute(f"SET LOCAL ROLE {qi(prev_role)}" if prev_role else "SET LOCAL ROLE NONE")
    conn.execute("SELECT set_config('governed_ontology.as_of', %s, true), "
                 "set_config('governed_ontology.known_at', %s, true)", (prev_as_of or "", prev_known_at or ""))
