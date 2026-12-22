"""Load source rows into the graph store as valid-time versions.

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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from functools import partial
from typing import Any

import psycopg

from . import access_history, db, source
from .dialect import AGE, Dialect, detect
from .policy import qi
from .spec import Label, Spec

SYSTEM = ("_key", "_valid_from", "_valid_to", "_loaded_at", "_closed_at", "_acl_now")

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


def ensure_load_log(conn: psycopg.Connection) -> None:
    """Create load_log once: first loads of several graphs may start at the same moment, and CREATE TABLE
    IF NOT EXISTS fails in one of two sessions that both create it."""
    if not conn.execute("SELECT to_regclass('governed_ontology.load_log')").fetchone()[0]:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.tables'))")
        conn.execute(LOAD_LOG)


class DuplicateKeyError(ValueError):
    """Two source rows with one key. without_values says it without the key, for the run history."""

    def __init__(self, message: str, value: str):
        super().__init__(f"{message}: {value}")
        self.without_values = message


@dataclass
class LoadStats:
    created: dict[str, int] = field(default_factory=dict)
    closed: dict[str, int] = field(default_factory=dict)
    unchanged: dict[str, int] = field(default_factory=dict)
    dangling_edges: dict[str, int] = field(default_factory=dict)  # a key that points at no row
    no_relation: dict[str, int] = field(default_factory=dict)  # a NULL key: the row has no such relation
    retired: dict[str, int] = field(default_factory=dict)  # open rows closed because the label left the spec
    # versions started at the load time although the label names a valid_from column:
    # the value was NULL, later than the load, or not after the version it replaces
    valid_from_fallback: dict[str, int] = field(default_factory=dict)
    # for the run history, not the load log
    rows_read: int = 0  # source rows, once for each label that reads them
    as_of: datetime | None = None

    def bump(self, bucket: str, label: str, n: int = 1) -> None:
        d = getattr(self, bucket)
        d[label] = d.get(label, 0) + n

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k)
                for k in ("created", "closed", "unchanged", "dangling_edges", "no_relation", "retired",
                          "valid_from_fallback")
                if k in ("created", "closed", "unchanged", "dangling_edges") or getattr(self, k)}


def _instant(v: Any) -> datetime | None:
    """A source change time as an aware datetime: timestamp without zone as UTC, a date at midnight UTC."""
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    if isinstance(v, date):
        return datetime.combine(v, time(), UTC)
    return None


def _start(stats: LoadStats, label: str, wanted: datetime | None, replaces: dict | None,
           as_of: datetime, count: bool = True, floor: datetime | None = None) -> datetime:
    """When a new version starts: wanted, if it is no later than the load, after the version it
    replaces, and not before floor, the end of the key's latest closed version (a row that comes
    back after a delete must not overlap its own history)."""
    if wanted is None:
        return as_of
    prev = datetime.fromisoformat(replaces["_valid_from"]) if replaces and "_valid_from" in replaces else None
    if wanted > as_of or (prev is not None and wanted <= prev) or (floor is not None and wanted < floor):
        if count:
            stats.bump("valid_from_fallback", label)
        return as_of
    return wanted


def _key(values: list[Any]) -> str:
    return json.dumps([db.to_agtype_value(v) for v in values], ensure_ascii=False)


BPCHAR_OID = 1042  # pg_type oid of character(n)
NO_PARENT = object()  # a row whose row_acl.from edge leads to no parent row


def _acl(row: dict[str, Any], label: Label) -> str | None:
    """The _acl a row with a column row ACL gets: a role, "" (nobody) or None (every reader)."""
    role = label.row_acl.role_for(row.get(label.row_acl.column))
    if role:
        return role
    return "" if label.row_acl.if_missing == "deny" else None  # no role has an empty name


def _payload(row: dict[str, Any], label: Label, inherited: Any = NO_PARENT) -> dict[str, Any]:
    """Properties of a version. inherited is the parent's _acl for a row_acl.from label."""
    cols = label.properties
    props = {c: db.to_agtype_value(row[c]) for c in cols if row.get(c) is not None}
    if label.row_acl:
        if label.row_acl.from_edge:
            acl = ("" if label.row_acl.if_missing == "deny" else None) if inherited is NO_PARENT else inherited
        else:
            acl = _acl(row, label)
        if acl is not None:
            props["_acl"] = acl
    return props


def _business(props: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in props.items() if k not in SYSTEM}


def _source_rows(src: psycopg.Connection, spec: Spec, label: Label, extra: set[str] = frozenset()) -> list[dict[str, Any]]:
    cols = set(label.properties) | set(label.key) | set(label.from_columns) | set(label.to_columns) | set(extra)
    if label.valid_from:
        cols.add(label.valid_from)
    if label.row_acl and label.row_acl.column:
        cols.add(label.row_acl.column)
    q = partial(source.qi, src)
    collist = ", ".join(q(c) for c in sorted(cols))
    schema, table = spec.source_of(label.table)
    cur = src.execute(f"SELECT {collist} FROM {q(schema)}.{q(table)}")
    names = [d.name for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    # char(n) pads its values with spaces that are not part of the value ('A  '::char(3)::text is 'A'),
    # so a char(n) key and a varchar column that references it get the same graph key
    padded = [d.name for d in cur.description if d.type_code == BPCHAR_OID]
    for r in rows:
        for c in padded:
            if isinstance(r[c], str):
                r[c] = r[c].rstrip(" ")
    return rows


def _open_versions(conn: psycopg.Connection, graph: str, label: Label,
                   ended: dict[str, datetime] | None = None,
                   with_acl: set[str] | None = None) -> dict[str, tuple[str, dict, str | None, str | None]]:
    """key -> (id, props, start_id, end_id) for versions whose _valid_to is missing.

    with_acl, when given, gets the label's name if any version, open or closed, has a row ACL value.

    ended, when given, is filled with key -> the latest _valid_to of the key's closed versions.
    """
    cols = "id, properties::text" + (", start_id, end_id" if label.is_edge else ", NULL, NULL")
    out = {}
    for gid, props, s, e in conn.execute(f"SELECT {cols} FROM {qi(graph)}.{qi(label.name)}"):
        p = db.loads(props)
        if "_key" not in p:
            continue
        if with_acl is not None and "_acl" in p:
            with_acl.add(label.name)
        if "_valid_to" not in p:
            out[p["_key"]] = (str(gid), p, None if s is None else str(s), None if e is None else str(e))
        elif ended is not None:
            t = datetime.fromisoformat(p["_valid_to"])
            if p["_key"] not in ended or t > ended[p["_key"]]:
                ended[p["_key"]] = t
    return out


CHUNK = 5000  # rows per statement when writing versions


def follow_acl(conn: psycopg.Connection, graph: str, label: str, d: Dialect) -> int:
    """Stamp past versions with the row ACL value their row has now, as _acl_now, where it differs.

    A past version is then shown only to a role that both values allow. "Now" is the row's open version,
    or for a deleted row its last one. A row that is now open to every reader adds no condition.
    """
    t = f"{qi(graph)}.{qi(label)}"
    rows = conn.execute(
        f"WITH v AS MATERIALIZED (SELECT id, properties, {d.prop('_key')} AS k, {d.prop('_acl')} AS acl, "
        f"{d.prop('_acl_now')} AS acl_now, {d.prop('_valid_from')}::timestamptz AS f, "
        f"{d.prop('_valid_to')}::timestamptz AS t FROM {t}), "
        # a stamp on the last version kept means a later one was pruned: that value stays the current one
        "latest AS (SELECT DISTINCT ON (k) k, CASE WHEN t IS NULL THEN acl ELSE coalesce(acl_now, acl) END AS acl "
        "FROM v ORDER BY k, t DESC NULLS FIRST, f DESC), "
        "want AS (SELECT v.id, v.properties, v.acl_now, CASE WHEN l.acl IS DISTINCT FROM v.acl THEN l.acl END AS w "
        "FROM v JOIN latest l USING (k) WHERE v.t IS NOT NULL) "
        "SELECT id::text, properties::text, w FROM want WHERE w IS DISTINCT FROM acl_now").fetchall()
    for i in range(0, len(rows), CHUNK):
        out = []
        for _, props, want in rows[i:i + CHUNK]:
            p = db.loads(props)
            p.pop("_acl_now", None)
            out.append(db.dumps(p if want is None else dict(p, _acl_now=want)))
        conn.execute(f"UPDATE {t} AS x SET properties = v.p::{d.props} FROM unnest(%s::text[], %s::text[]) AS v(id, p) "
                     f"WHERE x.id {d.eq} v.id::{d.gid}", ([r[0] for r in rows[i:i + CHUNK]], out))
    return len(rows)


class _Writes:
    """The writes of one label, sent a chunk at a time instead of one statement per row.

    Nothing in a load reads a label after it starts writing it, so writes can wait until flush().
    """

    def __init__(self, conn: psycopg.Connection, graph: str, label: str, edge: bool, dialect: Dialect = AGE):
        self.conn, self.table, self.edge, self.d = conn, f"{qi(graph)}.{qi(label)}", edge, dialect
        self.closes: list[tuple[str, str]] = []
        self.vertices: list[tuple[str, str]] = []  # key, properties
        self.edges: list[tuple[str, str, str]] = []  # start, end, properties

    def close(self, gid: str, props: dict, at: str, now: str) -> None:
        """End a version at valid time at; now is the wall-clock time of the load that closes it."""
        self.closes.append((gid, db.dumps(dict(props, _valid_to=at, _closed_at=now))))
        if len(self.closes) >= CHUNK:
            self._flush_closes()

    def add_vertex(self, key: str, props: dict) -> None:
        self.vertices.append((key, db.dumps(props)))

    def add_edge(self, start: str, end: str, props: dict) -> None:
        self.edges.append((start, end, db.dumps(props)))
        if len(self.edges) >= CHUNK:
            self._flush_edges()

    def _flush_closes(self) -> None:
        if self.closes:
            gids, props = map(list, zip(*self.closes))
            self.conn.execute(
                f"UPDATE {self.table} AS x SET properties = v.p::{self.d.props} "
                "FROM unnest(%s::text[], %s::text[]) AS v(id, p) "
                f"WHERE x.id {self.d.eq} v.id::{self.d.gid}", (gids, props))
            self.closes = []

    def _flush_edges(self) -> None:
        if self.edges:
            starts, ends, props = map(list, zip(*self.edges))
            self.conn.execute(
                f"INSERT INTO {self.table} (start_id, end_id, properties) "
                f"SELECT s::{self.d.gid}, e::{self.d.gid}, p::{self.d.props} "
                "FROM unnest(%s::text[], %s::text[], %s::text[]) AS v(s, e, p)", (starts, ends, props))
            self.edges = []

    def flush(self) -> dict[str, str]:
        """Write what is pending; returns key -> id of the vertices inserted."""
        self._flush_closes()
        self._flush_edges()
        made: dict[str, str] = {}
        for i in range(0, len(self.vertices), CHUNK):
            chunk = self.vertices[i:i + CHUNK]
            rows = self.conn.execute(
                f"INSERT INTO {self.table} (properties) SELECT p::{self.d.props} FROM unnest(%s::text[]) AS v(p) "
                f"RETURNING id::text, {self.d.prop('_key')}",
                ([p for _, p in chunk],)).fetchall()
            for gid, key in rows:
                made[key] = gid  # agtype strings cast to text come out unquoted
        if len(made) != len(self.vertices):
            raise RuntimeError(f"{self.table}: inserted {len(made)} vertices for {len(self.vertices)} keys")
        self.vertices = []
        return made


class _SqlStore:
    """The graph in PostgreSQL label tables (AGE or plain), written in the load's own transaction."""

    def __init__(self, conn: psycopg.Connection, graph: str, dialect: Dialect):
        self.conn, self.graph, self.d = conn, graph, dialect
        self.with_acl: set[str] = set()  # labels some of whose stored versions have a row ACL value

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield  # the writes are part of the load's PostgreSQL transaction

    def prepare(self, spec: Spec, as_of: datetime | None = None) -> None:
        self.d.ensure_graph(self.conn, self.graph)
        for l in spec.labels.values():
            self.d.ensure_label(self.conn, self.graph, l.name, l.is_edge)

    def open_versions(self, label: Label, ended: dict[str, datetime] | None = None):
        return _open_versions(self.conn, self.graph, label, ended, self.with_acl)

    def follow_acl(self, label: str, edge: bool) -> None:
        if label in self.with_acl:
            follow_acl(self.conn, self.graph, label, self.d)

    def record_readers(self, spec: Spec, as_of: datetime, loaded_at: datetime) -> None:
        access_history.record(self.conn, spec, as_of, loaded_at)

    def writes(self, label: str, edge: bool) -> _Writes:
        return _Writes(self.conn, self.graph, label, edge=edge, dialect=self.d)

    def labels(self) -> list[tuple[str, bool]]:
        return self.d.labels(self.conn, self.graph)


def load(graph_conn: psycopg.Connection, source_conn: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
         ontology_version: int | None = None, dialect: Dialect | None = None, store: Any = None) -> LoadStats:
    """Load the source into the graph. graph_conn holds the load log; store, when given, holds the graph
    (the neo4j store), else the graph's label tables in graph_conn."""
    if as_of is not None and as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    g = spec.graph
    if store is None:
        store = _SqlStore(graph_conn, g, dialect or detect(graph_conn, g, spec.store))
    stats = LoadStats()

    with graph_conn.transaction():
        ensure_load_log(graph_conn)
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
        stats.as_of = as_of
        at = as_of.isoformat()
        last = graph_conn.execute("SELECT max(as_of) FROM governed_ontology.load_log WHERE graph = %s", (g,)).fetchone()[0]
        if last is not None and as_of <= last:
            if not given:  # an earlier load was stamped ahead of this database's clock, e.g. by a client clock
                raise ValueError(f"the last load {last.isoformat()} is later than the database clock {at}; "
                                 "load again after that time, or pass an --as-of later than it")
            raise ValueError(f"as_of {at} must be later than the last load {last.isoformat()}")
        with store.transaction():
            _load_graph(store, source_conn, spec, stats, as_of, at, now)
            for name, edge in store.labels():
                store.follow_acl(name, edge)
            store.record_readers(spec, as_of, clock)

        graph_conn.execute(
            "INSERT INTO governed_ontology.load_log (graph, as_of, ontology_version, stats) VALUES (%s, %s, %s, %s::jsonb)",
            (g, as_of, ontology_version, json.dumps(stats.as_dict())),
        )
    return stats


def _load_graph(store: Any, source_conn: psycopg.Connection, spec: Spec, stats: LoadStats, as_of: datetime,
                at: str, now: str) -> None:
    """Compare the source with the open versions in store and write the differences."""
    store.prepare(spec, as_of)

    current: dict[str, dict[str, str]] = {}  # vertex label -> key -> open vertex id after this load
    starts: dict[str, datetime] = {}  # open vertex id -> when its version started
    # edges that point at a unique key other than the primary key: label -> those keys
    alt_keys: dict[str, set[tuple[str, ...]]] = {}
    for e in spec.edges():
        if e.to_key and list(e.to_key) != list(spec.labels[e.to_label].key):
            alt_keys.setdefault(e.to_label, set()).add(tuple(e.to_key))
    by_alt: dict[tuple[str, tuple[str, ...]], dict[str, str]] = {}
    for label in spec.vertices():
        ended_v: dict[str, datetime] = {}
        open_v = store.open_versions(label, ended_v)
        writes = store.writes(label.name, False)
        new_starts: dict[str, datetime] = {}
        seen: set[str] = set()
        ids: dict[str, str] = {}
        alts = alt_keys.get(label.name, set())
        extra = {c for a in alts for c in a}
        inherit: dict[str, str | None] | None = None  # parent key -> its _acl, for row_acl.from
        if label.row_acl and label.row_acl.from_edge:
            up = spec.labels[label.row_acl.from_edge]
            parent = spec.labels[up.to_label]
            pk = list(up.to_key or parent.key)
            inherit = {_key([r[c] for c in pk]): _acl(r, parent)
                       for r in _source_rows(source_conn, spec, parent, set(pk))}
            extra |= set(up.to_columns)
        rows = _source_rows(source_conn, spec, label, extra)
        stats.rows_read += len(rows)
        for row in rows:
            k = _key([row[c] for c in label.key])
            if k in seen:
                raise DuplicateKeyError(f"{label.name}: duplicate key in {label.table}", k)
            seen.add(k)
            if inherit is None:
                payload = _payload(row, label)
            else:
                ref = [row[c] for c in up.to_columns]
                found = None if any(v is None for v in ref) else _key(ref)
                payload = _payload(row, label, inherit[found] if found in inherit else NO_PARENT)
            old = open_v.get(k)
            if old and _business(old[1]) == payload:
                ids[k] = old[0]
                starts[old[0]] = datetime.fromisoformat(old[1].get("_valid_from") or at)
                stats.bump("unchanged", label.name)
                continue
            wanted = _instant(row[label.valid_from]) if label.valid_from else None
            if label.valid_from and wanted is None:
                stats.bump("valid_from_fallback", label.name)
            start = _start(stats, label.name, wanted, old[1] if old else None, as_of, floor=ended_v.get(k))
            if old:
                writes.close(old[0], old[1], start.isoformat(), now)
                stats.bump("closed", label.name)
            writes.add_vertex(k, dict(payload, _key=k, _valid_from=start.isoformat(), _loaded_at=now))
            new_starts[k] = start
            stats.bump("created", label.name)
        for k, (gid, props, _, _) in open_v.items():
            if k not in seen:
                writes.close(gid, props, at, now)
                stats.bump("closed", label.name)
        for k, gid in writes.flush().items():
            ids[k] = gid
            starts[gid] = new_starts[k]
        current[label.name] = ids
        for alt in alts:
            index: dict[str, str] = {}
            for row in rows:
                vals = [row[c] for c in alt]
                if any(v is None for v in vals):
                    continue
                ak = _key(vals)
                if ak in index:
                    raise DuplicateKeyError(f"{label.name}: {list(alt)} is not unique in {label.table}", ak)
                index[ak] = ids[_key([row[c] for c in label.key])]
            by_alt[(label.name, alt)] = index

    for label in spec.edges():
        ended_e: dict[str, datetime] = {}
        open_e = store.open_versions(label, ended_e)
        writes = store.writes(label.name, True)
        seen = set()
        counts: dict[str, int] = {}
        rows = _source_rows(source_conn, spec, label)
        stats.rows_read += len(rows)
        for row in rows:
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
            # never before either end's version starts, so the edge is not visible without its ends
            ends = max(starts.get(start, as_of), starts.get(end, as_of))
            if old and _business(old[1]) == payload:
                # only an end got a new version: the edge moves with it, but not before the
                # version it replaces began. If that end was back-dated before it, the old
                # version ends where it began and is never visible, which is right: its end
                # vertex version had ended by then. The key holds both ends' keys, so a change
                # in the valid_from column alone changes nothing here, as for a vertex.
                begin = max(ends, datetime.fromisoformat(old[1].get("_valid_from") or at))
            else:
                wanted = None
                if label.valid_from:
                    wanted = _instant(row[label.valid_from])
                    if wanted is None:
                        stats.bump("valid_from_fallback", label.name)
                    else:
                        wanted = max(wanted, ends)
                begin = _start(stats, label.name, wanted, old[1] if old else None, as_of,
                               count=bool(label.valid_from), floor=ended_e.get(k))
            if old:
                writes.close(old[0], old[1], begin.isoformat(), now)
                stats.bump("closed", label.name)
            writes.add_edge(start, end, dict(payload, _key=k, _valid_from=begin.isoformat(), _loaded_at=now))
            stats.bump("created", label.name)
        for k, (gid, props, _, _) in open_e.items():
            if k not in seen:
                writes.close(gid, props, at, now)
                stats.bump("closed", label.name)
        writes.flush()

    # labels the spec no longer lists: their open versions end at this load; history stays
    for name, is_edge in store.labels():
        if name in spec.labels:
            continue
        gone = Label(name=name, kind="edge" if is_edge else "vertex", table="")
        writes = store.writes(name, gone.is_edge)
        for _, (gid, props, _, _) in store.open_versions(gone).items():
            writes.close(gid, props, at, now)
            stats.bump("retired", name)
        writes.flush()
