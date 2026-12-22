"""What the dashboard draws: a sample of the graph, one vertex with its history, its neighbours, and a search.

For the stores that keep the graph in PostgreSQL tables. Every read is one read-only transaction as the
viewer's role, so row-level security filters it. A login that bypasses row-level security gets the same
time filter written out (``policy.time_check``): it sees every row of the instant, not every version at once.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from . import backend, db, policy
from .spec import Label, Spec
from .sqltext import qi

MAX_NODES = 250  # vertices drawn at once, shared between the labels
MAX_EDGES = 400  # edges per edge label among the drawn vertices
MAX_NEIGHBOURS = 30  # per edge label and direction
MAX_FOUND = 20  # search results
HISTORY_LOADS = 24  # newest loads looked at for a vertex's history
HISTORY_SECONDS = 3.0
STATEMENT_TIMEOUT = "15s"


def is_table_store(b: Any) -> bool:
    return isinstance(b, backend._TableBackend)


def drawn(label: Label, p: Any) -> dict[str, Any]:
    """A vertex as the page draws it."""
    p = p if isinstance(p, dict) else {}
    shown = {k: v for k, v in p.items() if not k.startswith("_")}
    acl = label.row_acl
    return {"label": label.name, "key": str(p.get("_key")),
            "text": str(shown.get("name") or shown.get("title") or (f"#{shown['id']}" if "id" in shown else p.get("_key"))),
            "group": None if acl is None else (p.get("_acl") or None) if acl.from_edge else shown.get(acl.column),
            "properties": shown}


class Reader:
    """Reads of one graph in a table store, inside a transaction that ``reading`` opened."""

    def __init__(self, b: Any, spec: Spec, bypass: bool):
        self.b, self.spec, self.conn, self.d, self.graph = b, spec, b.conn, b.dialect, spec.graph
        self.where = f" WHERE {policy.time_check(self.d)}" if bypass else ""
        self.bypass = bypass
        self.readable = {n for n, _ in b.readable_labels(spec.graph)}

    def table(self, label: str) -> str:
        t = f"{qi(self.graph)}.{qi(label)}"
        return f"(SELECT * FROM {t}{self.where})" if self.where else t

    def key(self, alias: str = "x") -> str:
        return self.d.prop("_key", f"{alias}.properties")

    def _ids(self, column: str) -> str:
        """A join that keeps rows whose column is one of the ids passed as text."""
        return f"JOIN unnest(%(ids)s::text::{self.d.gid}[]) i ON {column} {self.d.eq} i"

    @staticmethod
    def _array(ids: list[str]) -> str:
        return "{" + ",".join(ids) + "}"

    def count(self, label: str, most: int | None = None) -> int:
        limit = f" LIMIT {int(most)}" if most is not None else ""
        return self.conn.execute(f"SELECT count(*) FROM (SELECT 1 FROM {self.table(label)} x{limit}) y").fetchone()[0]

    def vertices(self, label: str, limit: int, ids: list[str] | None = None) -> list[tuple[str, dict[str, Any]]]:
        """(id, properties) in the order of the source key, which stays the same from one instant to the next."""
        if limit < 1 or ids == []:
            return []
        join = self._ids("x.id") if ids is not None else ""
        rows = self.conn.execute(f"SELECT x.id::text, x.properties::text FROM {self.table(label)} x {join} "
                                 f"ORDER BY {self.key()} LIMIT {int(limit)}",
                                 {"ids": self._array(ids)} if ids is not None else None).fetchall()
        return [(i, db.loads(p)) for i, p in rows]

    def edges(self, label: str, starts: list[str], limit: int) -> list[tuple[str, str]]:
        """(start id, end id) of the edges that start at one of the ids."""
        if not starts:
            return []
        return self.conn.execute(f"SELECT x.start_id::text, x.end_id::text FROM {self.table(label)} x "
                                 f"{self._ids('x.start_id')} ORDER BY {self.key()} LIMIT {int(limit)}",
                                 {"ids": self._array(starts)}).fetchall()

    def edges_between(self, label: str, starts: list[str], ends: list[str], limit: int) -> list[tuple[str, str]]:
        if not starts or not ends:
            return []
        return self.conn.execute(f"SELECT x.start_id::text, x.end_id::text FROM {self.table(label)} x "
                                 f"{self._ids('x.start_id')} JOIN unnest(%(ends)s::text::{self.d.gid}[]) j "
                                 f"ON x.end_id {self.d.eq} j ORDER BY {self.key()} LIMIT {int(limit)}",
                                 {"ids": self._array(starts), "ends": self._array(ends)}).fetchall()

    def vertex(self, label: str, key: str) -> tuple[str, dict[str, Any]] | None:
        row = self.conn.execute(f"SELECT x.id::text, x.properties::text FROM {self.table(label)} x "
                                f"WHERE {self.key()} = %s LIMIT 1", (key,)).fetchone()
        return (row[0], db.loads(row[1])) if row else None


@contextmanager
def reading(b: Any, spec: Spec, role: str | None, as_of: str | None, known_at: str | None = None) -> Iterator[Reader]:
    with b._reading(role, as_of, known_at) as conn:
        conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
        active, = conn.execute("SELECT row_security_active(%s)",
                               (f"{qi(spec.graph)}.{qi(b.dialect.vparent)}",)).fetchone()
        yield Reader(b, spec, bypass=not active)


def _sources_first(spec: Spec, names: list[str]) -> list[str]:
    """names so that a label comes before the labels its edges point to, as far as cycles allow."""
    out = {n: [e.to_label for e in spec.edges() if e.from_label == n and e.to_label != n and e.to_label in names]
           for n in names}
    depth: dict[str, int] = {}
    busy: set[str] = set()

    def rank(n: str) -> int:
        if n in depth:
            return depth[n]
        if n in busy:
            return 0
        busy.add(n)
        depth[n] = 1 + max((rank(m) for m in out[n]), default=0)
        busy.discard(n)
        return depth[n]
    return sorted(names, key=lambda n: -rank(n))


def _shares(have: dict[str, int], limit: int) -> dict[str, int]:
    """How many vertices of each label to draw: equal parts, and what a small label leaves goes to the others."""
    out: dict[str, int] = {}
    left, todo = limit, sorted(have, key=lambda n: have[n])
    while todo:
        n = todo.pop(0)
        out[n] = min(have[n], max(1, left // (len(todo) + 1)))
        left -= out[n]
    return out


def sample(r: Reader, labels: list[str], limit: int = MAX_NODES) -> dict[str, Any]:
    """Up to limit vertices of the labels, chosen so that they hang together, and the edges between them."""
    spec = r.spec
    names = [n for n in dict.fromkeys(labels) if n in spec.labels and not spec.labels[n].is_edge]
    denied = [{"label": n, "reason": f"permission denied for table {n}"} for n in names if n not in r.readable]
    names_read = [n for n in names if n in r.readable]
    have = {n: r.count(n, limit + 1) for n in names_read}
    share = _shares(have, limit)
    edge_labels = [e for e in spec.edges() if e.name in r.readable and e.from_label in have and e.to_label in have]
    kept: dict[str, dict[str, dict[str, Any]]] = {}
    for n in _sources_first(spec, names_read):
        wanted: list[str] = []
        for e in edge_labels:  # first the vertices that what is drawn already points to
            if e.to_label == n and e.from_label in kept:
                wanted += [end for _, end in r.edges(e.name, list(kept[e.from_label]), MAX_EDGES)]
        rows = dict(r.vertices(n, share[n], list(dict.fromkeys(wanted))))
        if len(rows) < share[n]:
            for i, p in r.vertices(n, share[n]):
                if len(rows) >= share[n]:
                    break
                rows.setdefault(i, p)
        kept[n] = rows
    truncated = [n for n in names_read if have[n] > len(kept[n])]
    edges = []
    for e in edge_labels:
        a, b = kept[e.from_label], kept[e.to_label]
        found = r.edges_between(e.name, list(a), list(b), MAX_EDGES + 1)
        if len(found) > MAX_EDGES:
            truncated.append(e.name)
        edges += [{"label": e.name, "from": [e.from_label, str(a[s].get("_key"))], "to": [e.to_label, str(b[t].get("_key"))]}
                  for s, t in found[:MAX_EDGES]]
    vertices = [drawn(spec.labels[n], p) for n in names_read for p in kept[n].values()]
    return {"labels": names, "vertices": vertices, "edges": edges, "denied": denied, "truncated": truncated}


def neighbours(r: Reader, label: str, key: str) -> dict[str, Any] | None:
    """The vertices one edge away from a vertex, and those edges; None when the role does not see the vertex."""
    if label not in r.readable or label not in r.spec.labels:
        return None
    me = r.vertex(label, key)
    if me is None:
        return None
    vertices, edges, truncated = [drawn(r.spec.labels[label], me[1])], [], []
    for e in r.spec.edges():
        if e.name not in r.readable:
            continue
        for mine, near, far, other in ((e.from_label, "start_id", "end_id", e.to_label),
                                       (e.to_label, "end_id", "start_id", e.from_label)):
            if mine != label or other not in r.readable:
                continue
            rows = r.conn.execute(
                f"SELECT v.properties::text FROM {r.table(e.name)} x JOIN {r.table(other)} v ON v.id {r.d.eq} x.{far} "
                f"WHERE x.{near} {r.d.eq} %s::text::{r.d.gid} ORDER BY {r.key('v')} LIMIT {MAX_NEIGHBOURS + 1}",
                (me[0],)).fetchall()
            if len(rows) > MAX_NEIGHBOURS:
                truncated.append(e.name)
            for (text,) in rows[:MAX_NEIGHBOURS]:
                v = drawn(r.spec.labels[other], db.loads(text))
                vertices.append(v)
                ends = [[label, key], [other, v["key"]]]
                edges.append({"label": e.name, "from": ends[near == "end_id"], "to": ends[near == "start_id"]})
    return {"vertices": vertices, "edges": edges, "truncated": truncated}


def history(r: Reader, label: str, key: str, loads: list[str], more: bool = False) -> dict[str, Any]:
    """What happened to a vertex in the role's view at each of the loads, given oldest first.

    A row that comes into the role's reach is "added": nothing says whether it was there before.
    more: there are older loads, so what the oldest one here shows may have been there already.
    """
    events: list[dict[str, Any]] = []
    started, last, later, first = time.monotonic(), None, None, True
    partial = more
    for t in reversed(loads):  # newest first, so that a slow store still answers about the latest
        if time.monotonic() - started > HISTORY_SECONDS:
            partial = True
            break
        r.conn.execute("SELECT set_config('governed_ontology.as_of', %s, true)", (t,))
        found = r.vertex(label, key)
        now = drawn(r.spec.labels[label], found[1])["properties"] if found else None
        if not first:
            if (now is None) != (last is None):
                events.append({"at": later, "change": "added" if now is None else "removed"})
            elif now is not None and now != last:
                fields = {k: [now.get(k), last.get(k)] for k in {**now, **last} if now.get(k) != last.get(k)}
                events.append({"at": later, "change": "changed", "fields": fields})
        first, last, later = False, now, t
    if last is not None and not partial:
        events.append({"at": later, "change": "added"})
    return {"events": events, "partial": partial}


def search(r: Reader, text: str) -> list[dict[str, Any]]:
    """Vertices whose name, title, id or key contains the text."""
    like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    out: list[dict[str, Any]] = []
    for l in r.spec.vertices():
        if l.name not in r.readable or len(out) >= MAX_FOUND:
            continue
        fields = " OR ".join(f"{r.d.prop(k, 'x.properties')} ILIKE %(like)s" for k in ("name", "title", "id", "_key"))
        rows = r.conn.execute(f"SELECT x.properties::text FROM {r.table(l.name)} x WHERE {fields} ORDER BY {r.key()} "
                              f"LIMIT {MAX_FOUND - len(out)}", {"like": like}).fetchall()
        out += [drawn(l, db.loads(p)) for p, in rows]
    return out


def roles_to_view_as(conn: psycopg.Connection, spec: Spec | None) -> list[str]:
    """Roles the login may switch to that belong to a reader or an approver of the graph, without system roles."""
    named = sorted({r for l in (spec.labels.values() if spec else []) for r in l.readers} | set(spec.approvers if spec else []))
    how = "SET" if conn.info.server_version >= 160000 else "MEMBER"
    return [r for r, in conn.execute(
        "SELECT r.rolname FROM pg_roles r WHERE r.rolname <> current_user AND NOT r.rolsuper AND NOT r.rolbypassrls "
        "AND r.rolname NOT LIKE 'pg\\_%%' AND pg_has_role(current_user, r.oid, %s) "
        "AND (cardinality(%s::text[]) = 0 OR EXISTS (SELECT 1 FROM pg_roles n WHERE n.rolname = ANY(%s) "
        "AND pg_has_role(r.oid, n.oid, 'MEMBER'))) ORDER BY 1", (how, named, named))]
