"""The graph store behind an ontology, and what the rest of the tool asks of it.

Reading the source, inferring relations, the spec and its approval do not depend on
the graph store; approval stays in PostgreSQL whatever the store. Everything that
creates, loads, polices or queries the graph goes through a backend (see issue #61).

Two stores live inside PostgreSQL, so row-level security enforces access in both:

* ``age``: Apache AGE. Queries are Cypher.
* ``postgres``: plain PostgreSQL with no extension. Label tables inherit from
  ``_vertex`` and ``_edge``; queries are read-only SQL, plus neighbour and path
  lookups that walk ``_edge`` with recursive SQL.

Two more keep the graph outside PostgreSQL and its governance in it: ``neo4j`` in Neo4j
Enterprise (see ``neo4j_backend``) and ``memgraph`` in Memgraph Enterprise (see
``memgraph_backend``), whose privileges enforce access.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

import psycopg

from . import access_history, db, instants, loader, policy
from . import audit as audit_mod
from . import snapshot as snapshot_mod
from .dialect import AGE, DIALECTS, POSTGRES, Dialect, detect
from .policy import qi

if TYPE_CHECKING:
    from .audit import ProbeResult
    from .loader import LoadStats
    from .spec import Spec


class BackendError(Exception):
    """A query the store refused, worded for the caller."""


class PermissionDenied(BackendError):
    """The role may not read what the query asks for."""


class QueryError(BackendError):
    """The query is malformed, writes, or uses something the store does not support."""


class GraphBackend(Protocol):
    name: str

    def apply(self, spec: Spec, indexes: bool = False) -> int:
        """Create the graph and labels and enforce the spec's access; returns indexes created."""

    def ensure_indexes(self, spec: Spec) -> int:
        """Index what the access checks look up; returns how many were created."""

    def render(self, spec: Spec) -> str:
        """What apply would run, as text, without a connection."""

    def load(self, source: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
             ontology_version: int | None = None) -> LoadStats:
        """Load source rows as a new point-in-time version."""

    def query(self, cypher: str, columns: list[str], *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> list[tuple]:
        """Run read-only Cypher on graph, as role if given, at as_of and known_at if given."""

    def count(self, label: str, edge: bool, *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> int:
        """Rows of a label the role sees; PermissionDenied when it may not read the label."""

    def readable_labels(self, graph: str) -> list[tuple[str, bool]]:
        """(label, is_edge) for each label of graph the current login may read."""

    def labels_with_rows(self, graph: str, labels: list[str]) -> set[str]:
        """The labels of graph, among those given, that hold at least one row (any version)."""

    def audit(self, spec: Spec, roles: list[str], as_of: datetime | None = None) -> list[ProbeResult]:
        """Query as each role and compare with what the spec allows."""

    def audit_without_grants(self, spec: Spec, as_of: datetime | None = None) -> list[ProbeResult]:
        """Probe as a throwaway principal that holds no grant: it must see nothing."""

    def grant_drift(self, spec: Spec) -> list[str]:
        """Access the store grants that the spec does not."""

    def snapshot(self, spec: Spec, at: datetime, target: str) -> Spec:
        """Copy the graph as of one instant into a new graph with the same access."""


_ASK = """CREATE FUNCTION pg_temp.governed_ontology_ask(q text) RETURNS SETOF record LANGUAGE plpgsql SECURITY DEFINER
AS $f$ BEGIN RETURN QUERY EXECUTE q; END $f$"""


class _TableBackend:
    """What both stores share: they keep the graph in PostgreSQL tables with row-level security."""

    name: str
    dialect: Dialect

    # Set for a server that logs in once and switches to each caller's role: the text of a query then runs where
    # PostgreSQL itself refuses to change the role again, whatever the text does (see _ask).
    sealed = False

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def apply(self, spec: Spec, indexes: bool = False) -> int:
        conn, made, d = self.conn, 0, self.dialect
        with conn.transaction():
            d.ensure_graph(conn, spec.graph)
            for l in spec.labels.values():
                if l.renamed_from:
                    if d.rename_label(conn, spec.graph, l.renamed_from, l.name, l.is_edge):
                        access_history.rename(conn, spec.graph, l.renamed_from, l.name)
            for l in spec.labels.values():
                d.ensure_label(conn, spec.graph, l.name, l.is_edge)
                if indexes:
                    made += len(db.ensure_indexes(conn, spec.graph, l.name, l.is_edge))
            # rows and loads from before past access was checked: the next load would do it too
            for name, _ in d.labels(conn, spec.graph):
                loader.follow_acl(conn, spec.graph, name, d)
            access_history.backfill(conn, spec.graph)
            conn.execute(policy.render(spec, transaction=False, dialect=d))
            instants.ensure(conn, replace=True)
        return made

    def ensure_indexes(self, spec: Spec) -> int:
        return sum(len(db.ensure_indexes(self.conn, spec.graph, l.name, l.is_edge)) for l in spec.labels.values())

    def render(self, spec: Spec) -> str:
        return policy.render(spec, dialect=self.dialect)

    def load(self, source: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
             ontology_version: int | None = None) -> LoadStats:
        return loader.load(self.conn, source, spec, as_of, ontology_version=ontology_version, dialect=self.dialect)

    @contextmanager
    def _reading(self, role: str | None, as_of: str | None, known_at: str | None):
        """A read-only transaction as role, at as_of and known_at; store errors become BackendError."""
        conn = self.conn
        try:
            with conn.transaction(force_rollback=self.sealed):  # nothing to keep: it only read
                if self.sealed:
                    conn.execute("SET TRANSACTION READ WRITE")  # for the function below, whatever the login's default
                    if role is not None:
                        conn.execute(f"SET LOCAL ROLE {qi(role)}")
                    conn.execute(_ASK)
                conn.execute("SET TRANSACTION READ ONLY")
                if role is not None and not self.sealed:
                    conn.execute(f"SET LOCAL ROLE {qi(role)}")
                if as_of is not None:
                    conn.execute("SELECT set_config('governed_ontology.as_of', %s, true)", (as_of,))
                if known_at is not None:
                    conn.execute("SELECT set_config('governed_ontology.known_at', %s, true)", (known_at,))
                yield conn
        except psycopg.errors.InsufficientPrivilege as e:
            raise PermissionDenied(e.diag.message_primary) from e
        except (psycopg.errors.SyntaxError, psycopg.errors.InvalidParameterValue,
                psycopg.errors.DatatypeMismatch, psycopg.errors.UndefinedObject,
                psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn,
                psycopg.errors.UndefinedFunction, psycopg.errors.InvalidTextRepresentation,
                psycopg.errors.ReadOnlySqlTransaction, psycopg.errors.FeatureNotSupported,
                psycopg.errors.QueryCanceled, psycopg.errors.InvalidTransactionState) as e:
            raise QueryError(e.diag.message_primary or str(e)) from e
        except ValueError as e:
            raise QueryError(str(e)) from e

    @staticmethod
    def _ask(conn: psycopg.Connection, body: str, types: list[str]) -> list[tuple]:
        """Rows of a caller's query, run inside a function of the caller's role that is SECURITY DEFINER: there
        PostgreSQL refuses SET ROLE and set_config('role', ...), also from text the query builds and runs."""
        cols = ", ".join(f"c{i} {t}" for i, t in enumerate(types))
        return conn.execute(f"SELECT * FROM pg_temp.governed_ontology_ask(%s) AS t({cols})", (body,)).fetchall()

    def count(self, label: str, edge: bool, *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> int:
        """Rows of a label the role sees at as_of; PermissionDenied when it may not read the label."""
        with self._reading(role, as_of, known_at) as conn:
            return conn.execute(f"SELECT count(*) FROM {qi(graph)}.{qi(label)}").fetchone()[0]

    def readable_labels(self, graph: str) -> list[tuple[str, bool]]:
        rows = self.conn.execute(
            f"SELECT x.name, x.is_edge FROM ({self.dialect.labels_sql(graph)}) x "
            "WHERE has_table_privilege(format('%%I.%%I', %s::text, x.name), 'SELECT') "
            "ORDER BY x.is_edge, x.name", (graph,)).fetchall()
        return [(name, bool(edge)) for name, edge in rows]

    def labels_with_rows(self, graph: str, labels: list[str]) -> set[str]:
        out = set()
        for name in labels:
            table = f"{qi(graph)}.{qi(name)}"
            if self.conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None:
                continue
            if self.conn.execute(f"SELECT EXISTS (SELECT 1 FROM {table})").fetchone()[0]:
                out.add(name)
        return out

    def audit(self, spec: Spec, roles: list[str], as_of: datetime | None = None) -> list[ProbeResult]:
        return audit_mod.run(self.conn, spec, roles, as_of, dialect=self.dialect)

    def audit_without_grants(self, spec: Spec, as_of: datetime | None = None) -> list[ProbeResult]:
        return audit_mod.run_without_grants(self.conn, spec, as_of, dialect=self.dialect)

    def grant_drift(self, spec: Spec) -> list[str]:
        return audit_mod.grant_drift(self.conn, spec, dialect=self.dialect)

    def snapshot(self, spec: Spec, at: datetime, target: str) -> Spec:
        return snapshot_mod.snapshot(self.conn, spec, at, target, dialect=self.dialect)


class AgeBackend(_TableBackend):
    """Apache AGE on PostgreSQL: label tables, row-level security, agtype. Queries are Cypher."""

    name = "age"
    dialect = AGE

    def query(self, cypher: str, columns: list[str], *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> list[tuple]:
        with self._reading(role, as_of, known_at) as conn:
            if self.sealed:
                return self._ask(conn, db.cypher_sql(graph, cypher, columns), ["ag_catalog.agtype"] * len(columns))
            return db.cypher(conn, graph, cypher, columns)

    def count(self, label: str, edge: bool, *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> int:
        pattern = f"()-[n:{label}]->()" if edge else f"(n:{label})"
        row = self.query(f"MATCH {pattern} RETURN count(n)", ["c"], graph=graph, role=role, as_of=as_of,
                         known_at=known_at)
        return int(str(row[0][0])) if row else 0


def _described(conn: psycopg.Connection, body: str) -> tuple[list[str], list[str]]:
    """The names and types of a query's columns. The server parses it for this and does not run it."""
    pg = conn.pgconn
    for res in (pg.prepare(b"", body.encode()), pg.describe_prepared(b"")):
        if res.status == psycopg.pq.ExecStatus.FATAL_ERROR:
            raise psycopg.errors.error_from_result(res)
    names, types = [], []
    for i in range(res.nfields):
        names.append((res.fname(i) or b"").decode())
        name, pseudo = conn.execute("SELECT format_type(t.oid, %s), typtype = 'p' FROM pg_type t WHERE t.oid = %s",
                                    (res.fmod(i), res.ftype(i))).fetchone()
        if pseudo:
            raise QueryError(f"column {names[-1]} has type {name}: cast it to text")
        types.append(name)
    if not names:
        raise QueryError("the statement returned no rows")
    return names, types


def _sql_text(sql: str) -> str:
    """sql without comments and with every quoted string, identifier and dollar body blanked."""
    out = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    out = re.sub(r"--[^\n]*", " ", out)
    out = re.sub(r"\$([A-Za-z_]*)\$.*?\$\1\$", "''", out, flags=re.S)
    return re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "''", out)


_READ_START = re.compile(r"^\s*\(*\s*(SELECT|WITH|VALUES|TABLE)\b", re.IGNORECASE)

MAX_HOPS = 4
DEFAULT_PATH_BUDGET = 100_000  # partial paths a path search may walk before it stops
MAX_PATH_BUDGET = 1_000_000


class PostgresBackend(_TableBackend):
    """Plain PostgreSQL, no extension: label tables inherit _vertex and _edge. Queries are SQL."""

    name = "postgres"
    dialect = POSTGRES

    def query(self, cypher: str, columns: list[str], *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> list[tuple]:
        raise QueryError(f"graph {graph} is in the postgres store, which has no Cypher: "
                         "use sql, neighbors or paths")

    def sql(self, sql: str, *, graph: str, role: str | None = None, as_of: str | None = None,
            known_at: str | None = None, max_rows: int = 1000) -> tuple[list[str], list[tuple], bool]:
        """Run one read-only SQL statement with the graph's schema first on the search path.

        Returns the column names, at most max_rows rows, and whether more rows were left out.
        The transaction is read-only and the statement is prepared, which the server allows
        for one statement only, so it cannot end the transaction or run a second statement;
        the rows it reads are whatever row-level security lets the role see.
        """
        text = _sql_text(sql)
        if ";" in text.rstrip().rstrip(";"):
            raise QueryError("one statement only")
        if not _READ_START.match(text):
            raise QueryError("only read queries are allowed (SELECT, WITH, VALUES or TABLE)")
        body = sql.rstrip().rstrip(";")
        with self._reading(role, as_of, known_at) as conn:
            conn.execute("SELECT set_config('search_path', %s, true)", (f"{qi(graph)}, pg_catalog",))
            if self.sealed:
                names, types = _described(conn, body)
                rows = self._ask(conn, f"SELECT * FROM (\n{body}\n) q LIMIT {int(max_rows) + 1}", types)
                return names, rows[:max_rows], len(rows) > max_rows
            cur = conn.cursor()
            # prepared: the server takes one statement only, and % is not read as a placeholder.
            # A cursor on the server, so rows past max_rows + 1 are never sent; it closes with the transaction.
            cur.execute(f"DECLARE governed_ontology_sql NO SCROLL CURSOR FOR {body}", prepare=True)
            cur.execute(f"FETCH FORWARD {int(max_rows) + 1} FROM governed_ontology_sql")
            if cur.description is None:
                raise QueryError("the statement returned no rows")
            cols = [c.name for c in cur.description]
            rows = cur.fetchall()
        return cols, rows[:max_rows], len(rows) > max_rows

    def _vertices(self, conn: psycopg.Connection, graph: str, ids: list[int]) -> dict[int, dict[str, Any]]:
        if not ids:
            return {}
        g = qi(graph)
        rows = conn.execute(
            f"SELECT v.id, c.relname, v.properties FROM {g}._vertex v JOIN pg_class c ON c.oid = v.tableoid "
            "WHERE v.id = ANY(%s)", (ids,)).fetchall()
        return {i: {"id": i, "label": label, "properties": props} for i, label, props in rows}

    def neighbors(self, vertex_id: int, *, graph: str, direction: str = "both", edge_label: str | None = None,
                  role: str | None = None, as_of: str | None = None, known_at: str | None = None,
                  limit: int = 200) -> list[dict[str, Any]]:
        """Edges at a vertex and the vertex at their other end, as far as the role may see both."""
        if direction not in ("out", "in", "both"):
            raise QueryError("direction is out, in or both")
        g = qi(graph)
        where = {"out": "e.start_id = %(v)s", "in": "e.end_id = %(v)s",
                 "both": "(e.start_id = %(v)s OR e.end_id = %(v)s)"}[direction]
        if edge_label is not None:
            where += " AND c.relname = %(label)s"
        with self._reading(role, as_of, known_at) as conn:
            rows = conn.execute(
                f"SELECT e.id, c.relname, e.start_id, e.end_id, e.properties FROM {g}._edge e "
                f"JOIN pg_class c ON c.oid = e.tableoid WHERE {where} ORDER BY e.id LIMIT %(n)s",
                {"v": vertex_id, "label": edge_label, "n": limit}).fetchall()
            others = self._vertices(conn, graph, sorted({s if s != vertex_id else t for _, _, s, t, _ in rows}))
        return [{"edge": {"id": i, "label": label, "start_id": s, "end_id": t, "properties": props},
                 "vertex": others.get(t if s == vertex_id else s)}
                for i, label, s, t, props in rows]

    def paths(self, start_id: int, *, graph: str, end_id: int | None = None, max_hops: int = 3,
              direction: str = "out", role: str | None = None, as_of: str | None = None,
              known_at: str | None = None, limit: int = 100,
              max_expanded: int = DEFAULT_PATH_BUDGET) -> dict[str, Any]:
        """Simple paths from start_id along edges the role may see, up to max_hops (at most 4).

        Each path is its vertex ids and edge ids in order; ``vertices`` holds every vertex on them.
        The search stops after max_expanded partial paths, shallowest first: then ``incomplete`` is
        true and longer or later paths may be missing. ``expanded`` says how many it walked.
        """
        if not 1 <= int(max_expanded) <= MAX_PATH_BUDGET:
            raise QueryError(f"max_expanded is 1 to {MAX_PATH_BUDGET}")
        if direction not in ("out", "both"):
            raise QueryError("direction is out or both")
        if not 1 <= int(max_hops) <= MAX_HOPS:
            raise QueryError(f"max_hops is 1 to {MAX_HOPS}")
        g = qi(graph)
        if direction == "out":
            step, nxt = "e.start_id = w.last", "e.end_id"
        else:
            step, nxt = "(e.start_id = w.last OR e.end_id = w.last)", \
                "CASE WHEN e.start_id = w.last THEN e.end_id ELSE e.start_id END"
        end = "AND w.last = %(end)s" if end_id is not None else ""
        with self._reading(role, as_of, known_at) as conn:
            # The LIMIT on w stops the recursion once more than budget partial paths exist: PostgreSQL
            # computes a recursive CTE only as far as it is read, one depth at a time.
            rows = conn.execute(
                f"""WITH RECURSIVE w(vs, es, last, depth) AS (
                      SELECT ARRAY[v.id], ARRAY[]::bigint[], v.id, 0 FROM {g}._vertex v WHERE v.id = %(start)s
                      UNION ALL
                      SELECT w.vs || {nxt}, w.es || e.id, {nxt}, w.depth + 1
                      FROM w JOIN {g}._edge e ON {step}
                      WHERE w.depth < %(hops)s AND NOT ({nxt} = ANY(w.vs))),
                    walked AS MATERIALIZED (SELECT * FROM w LIMIT %(budget)s + 2)  -- the start, budget, one more
                    SELECT c.n, x.vs, x.es FROM (SELECT greatest(count(*) - 1, 0) AS n FROM walked) c
                    LEFT JOIN LATERAL (SELECT w.vs, w.es FROM walked w WHERE w.depth > 0 {end}
                                       ORDER BY w.depth, w.vs, w.es LIMIT %(n)s) x ON true""",
                {"start": start_id, "end": end_id, "hops": int(max_hops), "n": limit + 1,
                 "budget": int(max_expanded)}).fetchall()
            expanded = rows[0][0]
            rows = [(vs, es) for _, vs, es in rows if vs is not None]
            found = rows[:limit]
            vertices = self._vertices(conn, graph, sorted({v for vs, _ in found for v in vs}))
        return {"paths": [{"vertices": list(vs), "edges": list(es)} for vs, es in found],
                "vertices": [vertices[v] for v in sorted(vertices)], "truncated": len(rows) > limit,
                "incomplete": expanded > max_expanded, "expanded": min(expanded, max_expanded)}


BACKENDS: dict[str, type] = {"age": AgeBackend, "postgres": PostgresBackend}


def _in_postgres(conn: psycopg.Connection, graph: str) -> str | None:
    for d in (AGE, POSTGRES):
        if d.graph_exists(conn, graph):
            return d.name
    return None


def for_connection(conn: psycopg.Connection, graph: str | None = None, store: str | None = None) -> Any:
    """The backend of graph: the store it lives in, else store, else AGE when installed, else postgres.

    conn is PostgreSQL. A graph in neither PostgreSQL store is looked for in Neo4j when
    GOVERNED_ONTOLOGY_NEO4J_URI is set, then in Memgraph when GOVERNED_ONTOLOGY_MEMGRAPH_URI is.
    """
    bolt = _bolt_stores()
    if store in bolt:
        if graph is not None and (found := _in_postgres(conn, graph)):
            raise ValueError(f"graph {graph} already exists in the {found} store, not {store}")
        if graph is not None:
            for other, (configured, cls) in bolt.items():
                if other != store and configured() and cls(conn).holds(graph):
                    raise ValueError(f"graph {graph} already exists in the {other} store, not {store}")
        return bolt[store][1](conn)
    configured = [(name, cls) for name, (is_set, cls) in bolt.items() if is_set()]
    if graph is not None and configured and _in_postgres(conn, graph) is None:
        for name, cls in configured:
            b = cls(conn)
            if b.holds(graph):
                if store is not None:
                    raise ValueError(f"graph {graph} already exists in the {name} store, not {store}")
                return b
    return BACKENDS[detect(conn, graph, store).name](conn)


def _bolt_stores() -> dict[str, tuple[Any, type]]:
    """The stores outside PostgreSQL: name -> (whether its settings are given, backend class)."""
    from . import memgraph_backend, neo4j_backend
    return {"neo4j": (neo4j_backend.configured, neo4j_backend.Neo4jBackend),
            "memgraph": (memgraph_backend.configured, memgraph_backend.MemgraphBackend)}


def for_spec(conn: psycopg.Connection, spec: Spec) -> Any:
    return for_connection(conn, spec.graph, spec.store)


def render(spec: Spec, store: str | None = None) -> str:
    """What apply would run, without a connection: the store named, else the spec's, else AGE."""
    if (store or spec.store) == "neo4j":
        from . import neo4j_backend
        return neo4j_backend.render(spec)
    if (store or spec.store) == "memgraph":
        from . import memgraph_backend
        return memgraph_backend.render(spec)
    return policy.render(spec, dialect=DIALECTS[store or spec.store or "age"])
