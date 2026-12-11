"""Load source rows into AGE as valid-time versions.

Every vertex and edge carries ``_key``, ``_valid_from`` and ``_valid_to``. A load
at time T compares the source with the open versions (``_valid_to`` missing):

* new or changed rows get a new version starting at T, the old one is closed at T
* rows gone from the source are closed at T
* an edge whose endpoint got a new vertex version is moved to that version

So at any instant there is one version per key, and edges connect versions that
are valid at the same instant.

``_loaded_at`` and ``_closed_at`` record the wall-clock time of the load that
created and closed a version (transaction time), so ``governed_ontology.known_at``
can show the graph as it stood at a past moment, before later loads changed it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg

from . import db
from .policy import qi
from .spec import Label, Spec

SYSTEM = ("_key", "_valid_from", "_valid_to", "_loaded_at", "_closed_at")

LOAD_LOG = """
CREATE SCHEMA IF NOT EXISTS governed_ontology;
CREATE TABLE IF NOT EXISTS governed_ontology.load_log (
  graph text NOT NULL,
  as_of timestamptz NOT NULL,
  loaded_by text NOT NULL DEFAULT current_user,
  loaded_at timestamptz NOT NULL DEFAULT now(),
  ontology_version int,
  stats jsonb NOT NULL
);
"""


@dataclass
class LoadStats:
    created: dict[str, int] = field(default_factory=dict)
    closed: dict[str, int] = field(default_factory=dict)
    unchanged: dict[str, int] = field(default_factory=dict)
    dangling_edges: dict[str, int] = field(default_factory=dict)  # a key that points at no row
    no_relation: dict[str, int] = field(default_factory=dict)  # a NULL key: the row has no such relation
    retired: dict[str, int] = field(default_factory=dict)  # open rows closed because the label left the spec

    def bump(self, bucket: str, label: str, n: int = 1) -> None:
        d = getattr(self, bucket)
        d[label] = d.get(label, 0) + n

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k)
                for k in ("created", "closed", "unchanged", "dangling_edges", "no_relation", "retired")
                if k not in ("no_relation", "retired") or getattr(self, k)}


def _key(values: list[Any]) -> str:
    return json.dumps([db.to_agtype_value(v) for v in values], ensure_ascii=False)


def _payload(row: dict[str, Any], label: Label) -> dict[str, Any]:
    cols = label.properties
    props = {c: db.to_agtype_value(row[c]) for c in cols if row.get(c) is not None}
    if label.row_acl:
        role = label.row_acl.role_for(row.get(label.row_acl.column))
        if role:
            props["_acl"] = role
        elif label.row_acl.if_missing == "deny":
            props["_acl"] = ""  # no role has an empty name, so nobody but the owner sees the row
    return props


def _business(props: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in props.items() if k not in SYSTEM}


def _source_rows(src: psycopg.Connection, schema: str, label: Label, extra: set[str] = frozenset()) -> list[dict[str, Any]]:
    cols = set(label.properties) | set(label.key) | set(label.from_columns) | set(label.to_columns) | set(extra)
    if label.row_acl:
        cols.add(label.row_acl.column)
    collist = ", ".join(qi(c) for c in sorted(cols))
    cur = src.execute(f"SELECT {collist} FROM {qi(schema)}.{qi(label.table)}")
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _open_versions(conn: psycopg.Connection, graph: str, label: Label) -> dict[str, tuple[str, dict, str | None, str | None]]:
    """key -> (id, props, start_id, end_id) for versions whose _valid_to is missing."""
    cols = "id, properties::text" + (", start_id, end_id" if label.is_edge else ", NULL, NULL")
    out = {}
    for gid, props, s, e in conn.execute(f"SELECT {cols} FROM {qi(graph)}.{qi(label.name)}"):
        p = db.loads(props)
        if "_valid_to" not in p and "_key" in p:
            out[p["_key"]] = (str(gid), p, None if s is None else str(s), None if e is None else str(e))
    return out


def _close(conn: psycopg.Connection, graph: str, label: str, gid: str, props: dict, at: str,
           now: str) -> None:
    """End a version at valid time at; now is the wall-clock time of the load that closes it."""
    props = dict(props, _valid_to=at, _closed_at=now)
    conn.execute(
        f"UPDATE {qi(graph)}.{qi(label)} SET properties = %s::ag_catalog.agtype WHERE id = %s::ag_catalog.graphid",
        (db.dumps(props), gid),
    )


def load(graph_conn: psycopg.Connection, source_conn: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
         ontology_version: int | None = None) -> LoadStats:
    if as_of is not None and as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    g = spec.graph
    stats = LoadStats()

    with graph_conn.transaction():
        graph_conn.execute(LOAD_LOG)
        graph_conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (g,))
        # transaction time of this load, read after the lock: a load that waited for another
        # must stamp a later time than everything that load wrote
        clock = graph_conn.execute("SELECT clock_timestamp()").fetchone()[0]
        if ontology_version is not None and graph_conn.execute(
                "SELECT to_regclass('governed_ontology.apply_log')").fetchone()[0]:
            # apply takes this lock too: a version applied while this load waited means the spec is stale
            applied = graph_conn.execute(
                "SELECT max(version) FROM governed_ontology.apply_log WHERE graph = %s", (g,)).fetchone()[0]
            if applied is not None and applied != ontology_version:
                raise ValueError(f"{g} v{applied} was applied after this load read v{ontology_version}; load again")
        now = clock.isoformat()
        # without a given time, valid time is the database's clock too: readers filter on the
        # database's now(), so a client clock ahead of it would put fresh rows in the future
        given = as_of is not None
        as_of = as_of or clock
        at = as_of.isoformat()
        last = graph_conn.execute("SELECT max(as_of) FROM governed_ontology.load_log WHERE graph = %s", (g,)).fetchone()[0]
        if last is not None and as_of <= last:
            if not given:  # an earlier load was stamped ahead of this database's clock, e.g. by a client clock
                raise ValueError(f"the last load {last.isoformat()} is later than the database clock {at}; "
                                 "load again after that time, or pass an --as-of later than it")
            raise ValueError(f"as_of {at} must be later than the last load {last.isoformat()}")
        db.ensure_graph(graph_conn, g)
        for l in spec.labels.values():
            db.ensure_label(graph_conn, g, l.name, l.is_edge)

        current: dict[str, dict[str, str]] = {}  # vertex label -> key -> open vertex id after this load
        # edges that point at a unique key other than the primary key: label -> those keys
        alt_keys: dict[str, set[tuple[str, ...]]] = {}
        for e in spec.edges():
            if e.to_key and list(e.to_key) != list(spec.labels[e.to_label].key):
                alt_keys.setdefault(e.to_label, set()).add(tuple(e.to_key))
        by_alt: dict[tuple[str, tuple[str, ...]], dict[str, str]] = {}
        for label in spec.vertices():
            open_v = _open_versions(graph_conn, g, label)
            seen: set[str] = set()
            ids: dict[str, str] = {}
            alts = alt_keys.get(label.name, set())
            extra = {c for a in alts for c in a}
            rows = _source_rows(source_conn, spec.schema, label, extra)
            for row in rows:
                k = _key([row[c] for c in label.key])
                if k in seen:
                    raise ValueError(f"{label.name}: duplicate key {k} in {label.table}")
                seen.add(k)
                payload = _payload(row, label)
                old = open_v.get(k)
                if old and _business(old[1]) == payload:
                    ids[k] = old[0]
                    stats.bump("unchanged", label.name)
                    continue
                if old:
                    _close(graph_conn, g, label.name, old[0], old[1], at, now)
                    stats.bump("closed", label.name)
                props = dict(payload, _key=k, _valid_from=at, _loaded_at=now)
                (gid,) = graph_conn.execute(
                    f"INSERT INTO {qi(g)}.{qi(label.name)} (properties) VALUES (%s::ag_catalog.agtype) RETURNING id",
                    (db.dumps(props),),
                ).fetchone()
                ids[k] = str(gid)
                stats.bump("created", label.name)
            for k, (gid, props, _, _) in open_v.items():
                if k not in seen:
                    _close(graph_conn, g, label.name, gid, props, at, now)
                    stats.bump("closed", label.name)
            current[label.name] = ids
            for alt in alts:
                index: dict[str, str] = {}
                for row in rows:
                    vals = [row[c] for c in alt]
                    if any(v is None for v in vals):
                        continue
                    ak = _key(vals)
                    if ak in index:
                        raise ValueError(f"{label.name}: {list(alt)} is not unique in {label.table} ({ak})")
                    index[ak] = ids[_key([row[c] for c in label.key])]
                by_alt[(label.name, alt)] = index

        for label in spec.edges():
            open_e = _open_versions(graph_conn, g, label)
            seen = set()
            counts: dict[str, int] = {}
            for row in _source_rows(source_conn, spec.schema, label):
                if any(row[c] is None for c in (*label.from_columns, *label.to_columns)):
                    stats.bump("no_relation", label.name)
                    continue
                fk = _key([row[c] for c in label.from_columns])
                tk = _key([row[c] for c in label.to_columns])
                start = current[label.from_label].get(fk)
                if label.to_key and list(label.to_key) != list(spec.labels[label.to_label].key):
                    end = by_alt[(label.to_label, tuple(label.to_key))].get(tk)
                else:
                    end = current[label.to_label].get(tk)
                if start is None or end is None:
                    stats.bump("dangling_edges", label.name)
                    continue
                base = f"{fk}->{tk}"
                n = counts.get(base, 0)
                counts[base] = n + 1
                k = base if n == 0 else f"{base}#{n}"
                seen.add(k)
                payload = _payload(row, label)
                old = open_e.get(k)
                if old and _business(old[1]) == payload and old[2] == start and old[3] == end:
                    stats.bump("unchanged", label.name)
                    continue
                if old:
                    _close(graph_conn, g, label.name, old[0], old[1], at, now)
                    stats.bump("closed", label.name)
                props = dict(payload, _key=k, _valid_from=at, _loaded_at=now)
                graph_conn.execute(
                    f"INSERT INTO {qi(g)}.{qi(label.name)} (start_id, end_id, properties) "
                    "VALUES (%s::ag_catalog.graphid, %s::ag_catalog.graphid, %s::ag_catalog.agtype)",
                    (start, end, db.dumps(props)),
                )
                stats.bump("created", label.name)
            for k, (gid, props, _, _) in open_e.items():
                if k not in seen:
                    _close(graph_conn, g, label.name, gid, props, at, now)
                    stats.bump("closed", label.name)

        # labels the spec no longer lists: their open versions end at this load; history stays
        for name, kind in graph_conn.execute(
            """SELECT lb.name, lb.kind FROM ag_catalog.ag_label lb JOIN ag_catalog.ag_graph gr ON gr.graphid = lb.graph
               WHERE gr.name = %s AND lb.name NOT IN ('_ag_label_vertex', '_ag_label_edge')""", (g,)
        ).fetchall():
            if name in spec.labels:
                continue
            gone = Label(name=name, kind="edge" if kind == "e" else "vertex", table="")
            for _, (gid, props, _, _) in _open_versions(graph_conn, g, gone).items():
                _close(graph_conn, g, name, gid, props, at, now)
                stats.bump("retired", name)

        graph_conn.execute(
            "INSERT INTO governed_ontology.load_log (graph, as_of, ontology_version, stats) VALUES (%s, %s, %s, %s::jsonb)",
            (g, as_of, ontology_version, json.dumps(stats.as_dict())),
        )
    return stats
