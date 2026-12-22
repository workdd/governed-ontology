"""Who could read each label at each load: what a query about the past checks besides today's access.

A past row is shown only when access allowed it then and allows it now:

* labels: today's grants, and the readers the label had at that load, kept here. A row is written
  when a load's readers differ from the load before it.
* rows: the row ACL value the version had (``_acl``), and the one the row's latest version has. When
  they differ, a load stamps the older versions with the latest value as ``_acl_now``
  (``loader.follow_acl``), so the policy compares two properties and looks nothing up.

Role membership is today's in both: PostgreSQL keeps no history of it.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import psycopg

from .spec import Spec

READER_HISTORY = """
CREATE SCHEMA IF NOT EXISTS governed_ontology;
CREATE TABLE IF NOT EXISTS governed_ontology.reader_history (
  graph text NOT NULL,
  as_of timestamptz NOT NULL,
  loaded_at timestamptz NOT NULL,
  readers jsonb NOT NULL,
  PRIMARY KEY (graph, as_of)
);
REVOKE ALL ON governed_ontology.reader_history FROM PUBLIC;
"""


def readers_of(spec: Spec) -> dict[str, list[str]]:
    return {l.name: sorted(set(l.readers)) for l in spec.labels.values()}


def _exists(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"governed_ontology.{table}",)).fetchone()[0]


def ensure(conn: psycopg.Connection) -> None:
    if not _exists(conn, "reader_history"):
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.tables'))")
        conn.execute(READER_HISTORY)


def record(conn: psycopg.Connection, spec: Spec, as_of: datetime, loaded_at: datetime) -> None:
    """Keep the readers of the load at as_of, if they are not those of the load before it."""
    ensure(conn)
    now = readers_of(spec)
    last = conn.execute("SELECT readers FROM governed_ontology.reader_history WHERE graph = %s "
                        "ORDER BY as_of DESC LIMIT 1", (spec.graph,)).fetchone()
    if last is None or last[0] != now:
        conn.execute("INSERT INTO governed_ontology.reader_history (graph, as_of, loaded_at, readers) "
                     "VALUES (%s, %s, %s, %s::jsonb)", (spec.graph, as_of, loaded_at, json.dumps(now)))


def from_versions(conn: psycopg.Connection, graph: str) -> list[tuple[datetime, datetime, dict[str, list[str]]]]:
    """(as_of, loaded_at, readers) of past loads, from the version each was loaded under, where it changed.

    For loads made before the history was kept. Loads from a spec file recorded no version: their
    readers are unknown, and today's access alone decides.
    """
    if not (_exists(conn, "load_log") and _exists(conn, "ontology_version")):
        return []
    rows = conn.execute(
        "SELECT l.as_of, l.loaded_at, v.spec->'labels' FROM (SELECT as_of, loaded_at, ontology_version, "
        "lag(ontology_version) OVER (ORDER BY as_of) AS before FROM governed_ontology.load_log WHERE graph = %s) l "
        "JOIN governed_ontology.ontology_version v ON v.graph = %s AND v.version = l.ontology_version "
        "WHERE l.before IS DISTINCT FROM l.ontology_version ORDER BY l.as_of", (graph, graph)).fetchall()
    names: dict[str, str] = {}  # a label's earlier name -> the name its rows have now
    out = []
    for as_of, loaded_at, labels in reversed(rows):
        for name, l in labels.items():
            if l.get("renamed_from"):
                names[l["renamed_from"]] = names.get(name, name)
        out.append((as_of, loaded_at, {names.get(n, n): sorted(set(l.get("readers") or [])) for n, l in labels.items()}))
    return out[::-1]


def backfill(conn: psycopg.Connection, graph: str) -> None:
    """Write from_versions once: at the first apply that finds loads and no history."""
    ensure(conn)
    if conn.execute("SELECT 1 FROM governed_ontology.reader_history WHERE graph = %s LIMIT 1", (graph,)).fetchone():
        return
    for as_of, loaded_at, readers in from_versions(conn, graph):
        conn.execute("INSERT INTO governed_ontology.reader_history (graph, as_of, loaded_at, readers) "
                     "VALUES (%s, %s, %s, %s::jsonb)", (graph, as_of, loaded_at, json.dumps(readers)))


def rename(conn: psycopg.Connection, graph: str, old: str, new: str) -> None:
    """A renamed label keeps its history of readers, as it keeps its rows."""
    if _exists(conn, "reader_history"):
        conn.execute("UPDATE governed_ontology.reader_history SET readers = (readers - %s) || "
                     "jsonb_build_object(%s::text, readers->%s) WHERE graph = %s AND readers ? %s",
                     (old, new, old, graph, old))


def could_read(conn: psycopg.Connection, role: str, readers: list[str]) -> bool:
    """Whether role is one of readers or uses the privileges of one, by today's membership."""
    return role in readers or conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_roles r, pg_roles w WHERE r.rolname = ANY(%s) AND w.rolname = %s "
        "AND pg_has_role(w.oid, r.oid, 'USAGE'))", (readers, role)).fetchone()[0]


def pick(entries: list[tuple[datetime, datetime, dict[str, list[str]]]], last: tuple[datetime, datetime] | None,
         t: datetime, k: datetime | None) -> dict[str, list[str]] | None:
    """The readers each label had at valid time t as known at k, from (as_of, loaded_at, readers) in order.

    None when t and k are at or after the last load: then only today's access counts. A label that
    entry does not name takes the first later entry that does, when it was first loaded.
    """
    if not entries or (last is not None and t >= last[0] and (k is None or k >= last[1])):
        return None
    at = max((i for i, (a, l, _) in enumerate(entries) if a <= t and (k is None or l <= k)), default=0)
    out: dict[str, list[str]] = {}
    for _, _, readers in entries[at:]:
        for name, who in readers.items():
            out.setdefault(name, who)
    return out


def readers_at(conn: psycopg.Connection, graph: str, t: datetime, k: datetime | None = None) -> dict[str, list[str]] | None:
    """pick, read as a login that may read the tables (the one that loads)."""
    if not (_exists(conn, "reader_history") and _exists(conn, "load_log")):
        return None
    if not conn.execute("SELECT has_table_privilege('governed_ontology.reader_history', 'SELECT') "
                        "AND has_table_privilege('governed_ontology.load_log', 'SELECT')").fetchone()[0]:
        raise ValueError("a check at a past instant needs a login that may read governed_ontology.reader_history "
                         "and load_log: the one that loads")
    entries: list[Any] = conn.execute("SELECT as_of, loaded_at, readers FROM governed_ontology.reader_history "
                                      "WHERE graph = %s ORDER BY as_of", (graph,)).fetchall()
    last = conn.execute("SELECT max(as_of), max(loaded_at) FROM governed_ontology.load_log WHERE graph = %s",
                        (graph,)).fetchone()
    return pick(entries, last if last[0] else None, t, k)


# The policies' side of pick, for the current role: tables it may not read at the instant asked about.
# SECURITY DEFINER because readers may not read who else reads a label. A role the session cannot act
# as gets every table refused.
BLOCKED_THEN = r"""
CREATE OR REPLACE FUNCTION governed_ontology.blocked_then(g text, who name) RETURNS oid[]
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE k timestamptz := governed_ontology.known_at(); t timestamptz := governed_ontology.as_of(); at timestamptz;
BEGIN
  IF k IS NULL AND nullif(current_setting('governed_ontology.as_of', true), '') IS NULL THEN RETURN '{}'; END IF;
  IF to_regclass('governed_ontology.reader_history') IS NULL OR to_regclass('governed_ontology.load_log') IS NULL THEN
    RETURN '{}';
  END IF;
  IF (SELECT t >= max(as_of) AND (k IS NULL OR k >= max(loaded_at)) FROM governed_ontology.load_log WHERE graph = g) THEN
    RETURN '{}';
  END IF;
  IF NOT (pg_has_role(session_user, who, 'USAGE') OR pg_has_role(session_user, who, 'SET')) THEN
    RETURN (SELECT coalesce(array_agg(c.oid), '{}') FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = g);
  END IF;
  SELECT coalesce(max(h.as_of) FILTER (WHERE h.as_of <= t AND (k IS NULL OR h.loaded_at <= k)), min(h.as_of)) INTO at
    FROM governed_ontology.reader_history h WHERE h.graph = g;
  RETURN (
    SELECT coalesce(array_agg(c.oid), '{}')
    FROM (SELECT DISTINCT ON (e.key) e.key, e.value
          FROM governed_ontology.reader_history h, jsonb_each(h.readers) e
          WHERE h.graph = g AND h.as_of >= at ORDER BY e.key, h.as_of) l
    JOIN pg_namespace n ON n.nspname = g
    JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = l.key
    WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(l.value) r(name)
                      JOIN pg_roles pr ON pr.rolname = r.name WHERE pg_has_role(who, pr.oid, 'USAGE')));
END $f$;
GRANT EXECUTE ON FUNCTION governed_ontology.blocked_then(text, name) TO PUBLIC;
"""
