"""The graph store behind an ontology, and what the rest of the tool asks of it.

Reading the source, inferring relations, the spec and its approval do not depend on
the graph store; approval stays in PostgreSQL whatever the store. Everything that
creates, loads, polices or queries the graph goes through a backend, so that another
store can be added next to Apache AGE (see issue #61).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Protocol

import psycopg

from . import audit as audit_mod
from . import db, loader, policy
from . import snapshot as snapshot_mod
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


class AgeBackend:
    """Apache AGE on PostgreSQL: label tables, row-level security, agtype."""

    name = "age"

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def apply(self, spec: Spec, indexes: bool = False) -> int:
        conn, made = self.conn, 0
        with conn.transaction():
            db.ensure_graph(conn, spec.graph)
            for l in spec.labels.values():
                if l.renamed_from:
                    db.rename_label(conn, spec.graph, l.renamed_from, l.name, l.is_edge)
            for l in spec.labels.values():
                db.ensure_label(conn, spec.graph, l.name, l.is_edge)
                if indexes:
                    made += len(db.ensure_indexes(conn, spec.graph, l.name, l.is_edge))
            conn.execute(policy.render(spec, transaction=False))
        return made

    def ensure_indexes(self, spec: Spec) -> int:
        return sum(len(db.ensure_indexes(self.conn, spec.graph, l.name, l.is_edge)) for l in spec.labels.values())

    @staticmethod
    def render(spec: Spec) -> str:
        return policy.render(spec)

    def load(self, source: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
             ontology_version: int | None = None) -> LoadStats:
        return loader.load(self.conn, source, spec, as_of, ontology_version=ontology_version)

    def query(self, cypher: str, columns: list[str], *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> list[tuple]:
        conn = self.conn
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                if role is not None:
                    conn.execute(f"SET LOCAL ROLE {qi(role)}")
                if as_of is not None:
                    conn.execute("SELECT set_config('governed_ontology.as_of', %s, true)", (as_of,))
                if known_at is not None:
                    conn.execute("SELECT set_config('governed_ontology.known_at', %s, true)", (known_at,))
                return db.cypher(conn, graph, cypher, columns)
        except psycopg.errors.InsufficientPrivilege as e:
            raise PermissionDenied(e.diag.message_primary) from e
        except (psycopg.errors.SyntaxError, psycopg.errors.InvalidParameterValue,
                psycopg.errors.DatatypeMismatch, psycopg.errors.UndefinedObject,
                psycopg.errors.ReadOnlySqlTransaction, psycopg.errors.FeatureNotSupported) as e:
            raise QueryError(e.diag.message_primary or str(e)) from e
        except ValueError as e:
            raise QueryError(str(e)) from e

    def readable_labels(self, graph: str) -> list[tuple[str, bool]]:
        rows = self.conn.execute(
            "SELECT l.name, l.kind FROM ag_catalog.ag_label l JOIN ag_catalog.ag_graph g ON g.graphid = l.graph "
            "WHERE g.name = %s AND l.name NOT LIKE '\\_ag\\_label\\_%%' "
            "AND has_table_privilege(l.relation, 'SELECT') ORDER BY l.kind DESC, l.name",
            (graph,),
        ).fetchall()
        return [(name, kind == "e") for name, kind in rows]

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
        return audit_mod.run(self.conn, spec, roles, as_of)

    def audit_without_grants(self, spec: Spec, as_of: datetime | None = None) -> list[ProbeResult]:
        return audit_mod.run_without_grants(self.conn, spec, as_of)

    def grant_drift(self, spec: Spec) -> list[str]:
        return audit_mod.grant_drift(self.conn, spec)

    def snapshot(self, spec: Spec, at: datetime, target: str) -> Spec:
        return snapshot_mod.snapshot(self.conn, spec, at, target)


BACKENDS: dict[str, type] = {"age": AgeBackend}


def for_connection(conn: psycopg.Connection, name: str = "age") -> AgeBackend:
    """The backend for a store connection. Only Apache AGE exists today."""
    try:
        return BACKENDS[name](conn)
    except KeyError:
        raise ValueError(f"unknown graph backend {name!r}; known: {', '.join(sorted(BACKENDS))}") from None
