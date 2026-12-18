"""What differs between the graph stores that keep a graph in PostgreSQL tables.

Both stores keep one table per label under a schema named after the graph, with an
``id`` column, a ``properties`` document and, for an edge, ``start_id`` and ``end_id``.
Every label table inherits from a vertex or edge parent table, so the same access
policy works on both: label tables get row-level security, the parents re-check the
child's privilege through ``tableoid``, and an edge needs both of its ends visible.

* ``age``: Apache AGE. Properties are ``agtype``, ids are ``graphid``, the catalog is
  ``ag_catalog.ag_label`` and the parents are ``_ag_label_vertex`` / ``_ag_label_edge``.
* ``postgres``: plain PostgreSQL, no extension. Properties are ``jsonb``, ids are
  ``bigint`` from one sequence per graph, and the parents are ``_vertex`` / ``_edge``.
  Label tables are found through ``pg_inherits``.

Shared modules (policy, loader, audit, snapshot, prune) take a dialect instead of
writing AGE's types and operators into their SQL.
"""

from __future__ import annotations

import psycopg

from . import db
from .sqltext import qi, ql


class Dialect:
    name: str
    props: str  # SQL type of the properties column
    gid: str  # SQL type of the id columns
    eq: str  # equality between two ids
    vparent: str
    eparent: str

    def prop(self, key: str, col: str = "properties") -> str:
        """SQL text of a property as text, NULL when absent."""
        raise NotImplementedError

    def graph_exists(self, conn: psycopg.Connection, graph: str) -> bool:
        raise NotImplementedError

    def ensure_graph(self, conn: psycopg.Connection, graph: str) -> None:
        raise NotImplementedError

    def ensure_label(self, conn: psycopg.Connection, graph: str, label: str, edge: bool) -> None:
        raise NotImplementedError

    def rename_label(self, conn: psycopg.Connection, graph: str, old: str, new: str, edge: bool) -> bool:
        raise NotImplementedError

    def labels_sql(self, graph: str) -> str:
        """A query returning (name text, is_edge boolean) for every label of graph, retired ones too."""
        raise NotImplementedError

    def labels(self, conn: psycopg.Connection, graph: str) -> list[tuple[str, bool]]:
        """Every label of the graph, vertices first, then by name."""
        rows = conn.execute(f"SELECT name, is_edge FROM ({self.labels_sql(graph)}) l ORDER BY is_edge, name").fetchall()
        return [(n, bool(e)) for n, e in rows]


class AgeDialect(Dialect):
    name = "age"
    props = "ag_catalog.agtype"
    gid = "ag_catalog.graphid"
    eq = "OPERATOR(ag_catalog.=)"
    vparent = "_ag_label_vertex"
    eparent = "_ag_label_edge"

    def prop(self, key: str, col: str = "properties") -> str:
        return (f"nullif(ag_catalog.agtype_access_operator(VARIADIC ARRAY[{col}, "
                f"'\"{key}\"'::ag_catalog.agtype])::text, 'null')")

    def graph_exists(self, conn, graph):
        # the parent table, not ag_catalog.ag_graph: a role without SELECT on the catalog must find it too
        return conn.execute("SELECT to_regclass(%s) IS NOT NULL",
                            (f"{qi(graph)}.{qi(self.vparent)}",)).fetchone()[0]

    def ensure_graph(self, conn, graph):
        db.ensure_graph(conn, graph)

    def ensure_label(self, conn, graph, label, edge):
        db.ensure_label(conn, graph, label, edge)

    def rename_label(self, conn, graph, old, new, edge):
        return db.rename_label(conn, graph, old, new, edge)

    def labels_sql(self, graph):
        return (f"SELECT lb.name::text AS name, lb.kind = 'e' AS is_edge FROM ag_catalog.ag_label lb "
                f"JOIN ag_catalog.ag_graph gr ON gr.graphid = lb.graph WHERE gr.name = {ql(graph)} "
                f"AND lb.name NOT IN ('_ag_label_vertex', '_ag_label_edge')")


class PostgresDialect(Dialect):
    name = "postgres"
    props = "jsonb"
    gid = "bigint"
    eq = "="
    vparent = "_vertex"
    eparent = "_edge"

    def prop(self, key: str, col: str = "properties") -> str:
        return f"({col} ->> {ql(key)})"

    def graph_exists(self, conn, graph):
        return conn.execute(
            "SELECT to_regclass(%s) IS NOT NULL AND to_regclass(%s) IS NOT NULL",
            (f"{qi(graph)}.{qi(self.vparent)}", f"{qi(graph)}.{qi(self.eparent)}")).fetchone()[0]

    def ensure_graph(self, conn, graph):
        g = qi(graph)
        seq = ql(f"{g}._id_seq")
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {g}")
        conn.execute(f"CREATE SEQUENCE IF NOT EXISTS {g}._id_seq")
        conn.execute(f"CREATE TABLE IF NOT EXISTS {g}._vertex ("
                     f"id bigint NOT NULL DEFAULT nextval({seq}::regclass), "
                     "properties jsonb NOT NULL DEFAULT '{}'::jsonb)")
        conn.execute(f"CREATE TABLE IF NOT EXISTS {g}._edge ("
                     f"id bigint NOT NULL DEFAULT nextval({seq}::regclass), "
                     "start_id bigint NOT NULL, end_id bigint NOT NULL, "
                     "properties jsonb NOT NULL DEFAULT '{}'::jsonb)")
        conn.execute(f"COMMENT ON SCHEMA {g} IS 'governed-ontology graph (postgres store)'")

    def _kind(self, conn, graph: str, label: str) -> bool | None:
        """True for an edge label, False for a vertex label, None when graph has no such label."""
        row = conn.execute(
            "SELECT p.relname = %s FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND p.relname IN (%s, %s) "
            "AND p.relnamespace = c.relnamespace",
            (self.eparent, graph, label, self.vparent, self.eparent)).fetchone()
        return None if row is None else bool(row[0])

    def ensure_label(self, conn, graph, label, edge):
        if label.startswith("_"):
            raise ValueError(f"label {label}: names starting with _ are reserved in the postgres store")
        kind = self._kind(conn, graph, label)
        if kind is not None:
            if kind != edge:
                raise ValueError(f"label {label} already exists in {graph} with a different kind")
            return
        if conn.execute("SELECT to_regclass(%s)", (f"{qi(graph)}.{qi(label)}",)).fetchone()[0]:
            raise ValueError(f"{graph}.{label} exists and is not a label table of the graph")
        parent = self.eparent if edge else self.vparent
        conn.execute(f"CREATE TABLE {qi(graph)}.{qi(label)} () INHERITS ({qi(graph)}.{qi(parent)})")

    def rename_label(self, conn, graph, old, new, edge):
        k_old, k_new = self._kind(conn, graph, old), self._kind(conn, graph, new)
        if k_old is None:
            return False
        if k_new is not None:
            raise ValueError(f"{graph} has both {old} and {new}: drop renamed_from from {new}, "
                             f"or give the label a name {graph} has not used")
        if k_old != edge:
            raise ValueError(f"label {old} in {graph} is not an {'edge' if edge else 'vertex'} label, cannot rename it to {new}")
        conn.execute(f"ALTER TABLE {qi(graph)}.{qi(old)} RENAME TO {qi(new)}")
        return True

    def labels_sql(self, graph):
        return (f"SELECT c.relname::text AS name, p.relname = {ql(self.eparent)} AS is_edge "
                f"FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                f"JOIN pg_class p ON p.oid = i.inhparent JOIN pg_namespace n ON n.oid = p.relnamespace "
                f"WHERE n.nspname = {ql(graph)} AND p.relname IN ({ql(self.vparent)}, {ql(self.eparent)}) "
                f"AND c.relnamespace = p.relnamespace")


AGE = AgeDialect()
POSTGRES = PostgresDialect()
DIALECTS = {"age": AGE, "postgres": POSTGRES}


def age_installed(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'age')").fetchone()[0]


def detect(conn: psycopg.Connection, graph: str | None = None, store: str | None = None) -> Dialect:
    """The store of graph: the one it already lives in, else store, else AGE when installed.

    A graph that exists keeps its store; asking for the other one is an error rather than
    a second graph of the same name.
    """
    if store is not None and store not in DIALECTS:
        raise ValueError(f"unknown graph store {store!r}; known: {', '.join(sorted(DIALECTS))}")
    if graph is not None:
        for d in (AGE, POSTGRES):
            if d.graph_exists(conn, graph):
                if store is not None and store != d.name:
                    raise ValueError(f"graph {graph} already exists in the {d.name} store, not {store}")
                return d
    if store is not None:
        return DIALECTS[store]
    return AGE if age_installed(conn) else POSTGRES
