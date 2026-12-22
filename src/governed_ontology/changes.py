"""What changed in a graph between two of its instants, as the current role may see them.

Each side is read at its own ``as_of``, so the access rules of a past instant apply to both. A row is
matched by its key: seen at both instants with other values it is changed, seen at one only it is added
or removed. That is the role's view: a row that moved into its reach is added, and nothing says that it
was there before. Only versions not valid at the other instant leave the store, so what is sent follows the
changes, not the size of the graph.

A label the role could not read at one of the instants is left out and named, since every row of it
would look added.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from . import backend, db, instants
from .policy import qi

MAX_ROWS = 200_000  # versions read per label and instant; past it the counts are a lower bound


def _shown(p: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in p.items() if not k.startswith("_")}


def _sql_side(b: Any, graph: str, label: str, edge: bool, t: datetime, other: datetime) -> list[tuple]:
    """(key, properties, [start label, key], [end label, key]) of versions the role sees at t that are not valid at other."""
    d = b.dialect
    f, u = (f"{d.prop(k, 'x.properties')}::timestamptz" for k in ("_valid_from", "_valid_to"))

    def valid(p: str) -> str:
        return f"({f} <= %({p})s AND ({u} IS NULL OR {u} > %({p})s))"
    ends = "x.start_id::text, x.end_id::text" if edge else "NULL, NULL"
    with b._reading(None, t.isoformat(), None) as conn:
        # valid at t too: a login that bypasses row-level security sees every version
        rows = conn.execute(f"SELECT {d.prop('_key', 'x.properties')}, x.properties::text, {ends} "
                            f"FROM {qi(graph)}.{qi(label)} x WHERE {valid('t')} AND NOT {valid('o')} "
                            f"LIMIT {MAX_ROWS + 1}", {"t": t, "o": other}).fetchall()
        # the ends in a second query: joined above, the planner takes the changed edges for one, and
        # without the id indexes (apply --no-indexes) reads every vertex once per edge
        ids = sorted({i for r in rows for i in r[2:] if i is not None})
        at = {i: [name, k] for i, name, k in conn.execute(
            f"SELECT v.id::text, c.relname::text, {d.prop('_key', 'v.properties')} FROM {qi(graph)}.{qi(d.vparent)} v "
            f"JOIN unnest(%s::text::{d.gid}[]) i ON v.id {d.eq} i JOIN pg_class c ON c.oid = v.tableoid",
            ("{" + ",".join(ids) + "}",))} if ids else {}
    return [(k, db.loads(p), at.get(i), at.get(j)) for k, p, i, j in rows if not edge or (i in at and j in at)]


def _unreadable(b: Any, graph: str, t: datetime) -> set[str]:
    """Labels the role reads today and could not read at t."""
    if b.name == "neo4j":
        return b.unreadable_then(graph, t)
    conn = b.conn
    if not conn.execute("SELECT to_regprocedure('governed_ontology.blocked_then(text, name)') IS NOT NULL").fetchone()[0]:
        return set()
    with b._reading(None, t.isoformat(), None):
        if not conn.execute("SELECT row_security_active(%s)", (f"{qi(graph)}.{qi(b.dialect.vparent)}",)).fetchone()[0]:
            return set()
        return {n for n, in conn.execute(
            "SELECT relname::text FROM pg_class WHERE oid = ANY(governed_ontology.blocked_then(%s, current_user))", (graph,))}


def compare(conn: psycopg.Connection, graph: str, start: datetime, end: datetime | None = None,
            labels: list[str] | None = None, limit: int = 200) -> dict[str, Any]:
    """Counts per label, and up to limit changes, from start to end (default: now)."""
    b = backend.for_connection(conn, graph)
    if b.name == "memgraph":
        raise instants.InstantError("the memgraph store keeps the current graph only: there are no past instants")
    end = end or conn.execute("SELECT now()").fetchone()[0]
    names = b.readable_labels(graph)
    if labels:
        unknown = set(labels) - {n for n, _ in names}
        if unknown:
            raise instants.InstantError(f"no label {', '.join(sorted(unknown))} that this role may read")
        names = [(n, e) for n, e in names if n in labels]
    hidden = _unreadable(b, graph, start) | _unreadable(b, graph, end)
    out: dict[str, Any] = {
        "graph": graph, "from": start.isoformat(), "to": end.isoformat(), "labels": {}, "changes": [],
        "truncated": False, "incomplete": [], "not_compared": sorted(n for n, _ in names if n in hidden)}
    warnings = [instants.warning(t.isoformat(), near) for t in (start, end)
                if (near := instants.thinned(conn, graph, t)) is not None]
    if warnings:
        out["warnings"] = warnings
    listed: list[dict[str, Any]] = []
    for name, edge in names:
        if name in hidden:
            continue
        side = b.changed_rows if b.name == "neo4j" else (lambda *a: _sql_side(b, *a))
        before, after = side(graph, name, edge, start, end), side(graph, name, edge, end, start)
        if max(len(before), len(after)) > MAX_ROWS:
            out["incomplete"].append(name)
        old, new = ({r[0]: r[1:] for r in rows} for rows in (before, after))
        counts = {"added": 0, "removed": 0, "changed": 0}
        for key in sorted(old.keys() | new.keys(), key=lambda k: (len(str(k)), str(k))):
            o, n = old.get(key), new.get(key)
            item: dict[str, Any] = {"label": name, "kind": "edge" if edge else "vertex", "key": key}
            if o and n:
                op, np = _shown(o[0]), _shown(n[0])
                fields = {k: [op.get(k), np.get(k)] for k in [*op, *(k for k in np if k not in op)] if op.get(k) != np.get(k)}
                if edge and o[1:] != n[1:]:
                    item["was_from"], item["was_to"] = o[1:]
                elif not fields:
                    continue  # a new version of an edge whose end changed, or of the row's access: nothing to see here
                item |= {"change": "changed", "fields": fields}
            else:
                item |= {"change": "added" if n else "removed", "properties": _shown((n or o)[0])}
            if edge:
                item["from"], item["to"] = (n or o)[1:]
            whole = _shown((n or o)[0])
            text = whole.get("name") or whole.get("title")
            if text:
                item["text"] = str(text)
            counts[item["change"]] += 1
            if len(listed) < limit:
                listed.append(item)
            else:
                out["truncated"] = True
        if any(counts.values()):
            out["labels"][name] = {"kind": "edge" if edge else "vertex", **counts}
    out["changes"] = listed
    return out


def render(r: dict[str, Any]) -> str:
    """A comparison as text."""
    lines = [f"{r['graph']}: from {r['from']} to {r['to']}"]
    lines += [f"warning: {w}" for w in r.get("warnings", [])]
    if r["not_compared"]:
        lines.append(f"not compared, because this role could not read them at one of the two: {', '.join(r['not_compared'])}")
    if r["incomplete"]:
        lines.append(f"more than {MAX_ROWS} versions, so the counts are a lower bound: {', '.join(r['incomplete'])}")
    if not r["labels"]:
        lines.append("no change that this role may see")
    for name, c in r["labels"].items():
        lines.append(f"{name}: " + ", ".join(f"{c[k]} {k}" for k in ("added", "removed", "changed") if c[k]))
        for x in (x for x in r["changes"] if x["label"] == name):
            sign = {"added": "+", "removed": "-", "changed": "~"}[x["change"]]
            what = f"  {sign} " + (f"{x['from'][0]} {x['from'][1]} to {x['to'][0]} {x['to'][1]}" if x.get("from") else x["key"])
            what += f" {x['text']}" if x.get("text") else ""
            if x.get("was_to") is not None:
                what += f"  was {x['was_from'][1]} to {x['was_to'][1]}"
            lines.append(what + "".join(f"  {k}: {a} -> {b}" for k, (a, b) in x.get("fields", {}).items()))
    if r["truncated"]:
        lines.append("more changes are left out: raise --limit or name a --label")
    return "\n".join(lines)
