"""Retention: delete versions whose valid time ended before a date."""

from __future__ import annotations

import json
from datetime import datetime

import psycopg

from .dialect import Dialect, detect
from .policy import qi

PRUNE_LOG = """
CREATE SCHEMA IF NOT EXISTS governed_ontology;
CREATE TABLE IF NOT EXISTS governed_ontology.prune_log (
  graph text NOT NULL,
  before timestamptz NOT NULL,
  pruned_by text NOT NULL DEFAULT current_user,
  pruned_at timestamptz NOT NULL DEFAULT now(),
  counts jsonb NOT NULL
);
"""


def _labels(conn: psycopg.Connection, graph: str, dialect: Dialect | None = None) -> list[tuple[str, bool]]:
    """Every label of the graph, retired ones too, vertices first."""
    return (dialect or detect(conn, graph)).labels(conn, graph)


def prune(conn: psycopg.Connection, graph: str, before: datetime, apply: bool = False,
          dialect: Dialect | None = None) -> dict[str, int]:
    """Versions whose valid time ended before `before`, per label, and edges into such vertex versions.

    Without apply, only counts them. With apply, deletes them in one transaction under the load
    lock and records the run in governed_ontology.prune_log. Open versions are never deleted.
    """
    if before.tzinfo is None:
        raise ValueError("before must be timezone-aware")
    d = dialect or detect(conn, graph)
    vt = d.prop("_valid_to")
    ended = f"{vt} IS NOT NULL AND {vt}::timestamptz < %s"
    counts: dict[str, int] = {}
    with conn.transaction(force_rollback=not apply):
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (graph,))
        conn.execute(f"CREATE TEMP TABLE governed_ontology_pruned (id {d.gid}) ON COMMIT DROP")
        labels = _labels(conn, graph, d)
        pruned_vertices = False
        analyzed = False
        for name, edge in labels:
            t = f"{qi(graph)}.{qi(name)}"
            if edge and pruned_vertices and not analyzed:
                conn.execute("CREATE INDEX ON governed_ontology_pruned (id)")
                conn.execute("ANALYZE governed_ontology_pruned")  # temp tables get no statistics on their own
                analyzed = True
            if edge:
                n = conn.execute(f"DELETE FROM {t} WHERE {ended}", (before,)).rowcount
                if pruned_vertices:
                    # one join per end, not an OR inside EXISTS: an OR makes every edge scan the deleted ids
                    for end in ("start_id", "end_id"):
                        n += conn.execute(
                            f"DELETE FROM {t} e USING governed_ontology_pruned p "
                            f"WHERE e.{end} {d.eq} p.id").rowcount
            else:
                n = conn.execute(
                    f"WITH d AS (DELETE FROM {t} WHERE {ended} RETURNING id) "
                    "INSERT INTO governed_ontology_pruned SELECT id FROM d", (before,)).rowcount
            if not edge and n:
                pruned_vertices = True
            if n:
                counts[name] = n
        if apply:
            conn.execute(PRUNE_LOG)
            conn.execute("INSERT INTO governed_ontology.prune_log (graph, before, counts) VALUES (%s, %s, %s::jsonb)",
                         (graph, before, json.dumps(counts)))
    return counts


def last_prune(conn: psycopg.Connection, graph: str) -> datetime | None:
    if not conn.execute("SELECT to_regclass('governed_ontology.prune_log')").fetchone()[0]:
        return None
    return conn.execute("SELECT max(before) FROM governed_ontology.prune_log WHERE graph = %s", (graph,)).fetchone()[0]
