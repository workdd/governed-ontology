"""Carry a reviewed spec's decisions over to a fresh draft of the same source schema.

Labels are matched by what they read, not by name: a vertex by its source table, an
edge by its table and the columns of its two ends. A matched label keeps the reviewed
name, direction, row ACL, governance and key. Carrying over never widens access: a
label keeps only the readers and properties the reviewed spec gave it that still exist
at the source; roles or columns the source added are reported, not added.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .spec import Label, Spec, mentioned_labels

if TYPE_CHECKING:
    from .introspect import Table


@dataclass
class Carried:
    spec: Spec
    kept: list[str] = field(default_factory=list)  # reviewed labels found again
    new: list[str] = field(default_factory=list)  # drafted labels the reviewed spec did not have
    excluded: list[str] = field(default_factory=list)  # drafted labels the reviewed spec excludes
    dropped: list[str] = field(default_factory=list)  # reviewed labels whose source is gone
    notes: list[str] = field(default_factory=list)


def _end(spec: Spec, label: str | None, columns: list[str]) -> tuple[str, tuple[str, ...]]:
    return spec.labels[label].table, tuple(columns)


def _edge_ends(spec: Spec, l: Label) -> tuple[tuple, tuple]:
    return _end(spec, l.from_label, l.from_columns), _end(spec, l.to_label, l.to_columns)


def _edge_key(spec: Spec, l: Label) -> tuple:
    return l.table, frozenset(_edge_ends(spec, l))


def excluded_by(entries: list[str], l: Label) -> str | None:
    """The exclude entry that leaves label l out: `table`, or `table:col,col` for one edge's columns."""
    for e in entries:
        table, _, cols = e.partition(":")
        if table != l.table:
            continue
        if not cols:
            return e
        want = {c.strip() for c in cols.split(",") if c.strip()}
        if l.is_edge and want in ({*l.from_columns}, {*l.to_columns}):
            return e
    return None


def _source_exists(l: Label, tables: dict[str, Table]) -> bool:
    t = tables.get(l.table)
    if t is None:
        return False
    cols = set(t.columns)
    need = set(l.key) | set(l.from_columns) | set(l.to_columns)
    if l.row_acl and l.row_acl.column:
        need.add(l.row_acl.column)
    return need <= cols


def carry_over(draft: Spec, reviewed: Spec, tables: dict[str, Table]) -> Carried:
    """A spec for draft's schema that keeps reviewed's decisions.

    tables: the source tables as they are now (read_tables), for their columns and readers.
    """
    out = Spec(
        graph=reviewed.graph,
        version=reviewed.version + 1,
        schema=draft.schema,
        extra_schemas=list(draft.extra_schemas),
        approvers=list(reviewed.approvers),
        min_approvals=reviewed.min_approvals,
        vle_roles=list(reviewed.vle_roles),
        naming=copy.deepcopy(draft.naming or reviewed.naming),
        exclude=list(reviewed.exclude),
        store=reviewed.store,
    )
    res = Carried(out)
    if draft.schemas != reviewed.schemas:
        res.notes.append(f"source schemas {reviewed.schemas} -> {draft.schemas}: labels are matched by table name")

    # vertices: by source table
    drafted_v = {l.table: l for l in draft.vertices()}
    vname: dict[str, str] = {}  # draft vertex name -> name in the result
    held: set[str] = set()  # tables of reviewed vertices dropped here: never re-drafted with the source's grants
    for r in reviewed.vertices():
        d = drafted_v.get(r.table)
        if d is None or not _source_exists(r, tables):
            res.dropped.append(f"{r.name} (source {r.table} " + ("is gone)" if d is None else "lost a key or row ACL column)"))
            held.add(r.table)
            continue
        out.labels[r.name] = _merge(r, d, tables[r.table], res)
        vname[d.name] = r.name
        res.kept.append(r.name)
    for d in draft.vertices():
        if d.name in vname:
            continue
        if d.table in held:
            # drafted afresh it would carry every source reader and column and no row ACL:
            # a reviewed label must not come back wider than it was reviewed
            res.notes.append(f"{d.name}: {d.table} had a reviewed label that was dropped; "
                             "not drafted again, add it back by hand after review")
            continue
        why = excluded_by(out.exclude, d)
        if why:
            res.excluded.append(f"{d.name} ({why})")
            continue
        vname[d.name] = _free(out, d.name, res)
        out.labels[vname[d.name]] = _renamed(d, vname[d.name])
        res.new.append(vname[d.name])

    # edges: by table and the columns of both ends, in either direction
    drafted_e = {}
    for d in draft.edges():
        drafted_e.setdefault(_edge_key(draft, d), d)
    taken: set[int] = set()
    for r in reviewed.edges():
        ends_ok = r.from_label in out.labels and r.to_label in out.labels
        key = _edge_key(reviewed, r)
        d = drafted_e.get(key)
        if d is not None:
            taken.add(id(d))
        if not ends_ok or not _source_exists(r, tables):
            res.dropped.append(f"{r.name} (" + ("an end vertex was dropped)" if not ends_ok else "source columns are gone)"))
            continue
        if d is None:  # added by hand or by an earlier --infer: kept while its source still exists
            out.labels[r.name] = _merge(r, r, tables[r.table], res)
            res.kept.append(r.name)
            res.notes.append(f"{r.name}: not drafted from a foreign key this time; kept from the reviewed spec")
            continue
        out.labels[r.name] = _merge(r, d, tables[r.table], res)
        res.kept.append(r.name)
    for d in draft.edges():
        if id(d) in taken:
            continue
        why = excluded_by(out.exclude, d)
        if why:
            res.excluded.append(f"{d.name} ({why})")
            continue
        if d.from_label not in vname or d.to_label not in vname:
            res.excluded.append(f"{d.name} (an end vertex is excluded)")
            continue
        name = _free(out, d.name, res)
        e = _renamed(d, name)
        e.from_label, e.to_label = vname[d.from_label], vname[d.to_label]
        out.labels[name] = e
        res.new.append(name)
    kept = set(res.kept)  # a reviewed label under its reviewed name; a drafted one may reuse a dropped name
    for key, t in reviewed.terms.items():
        gone = [n for n in t.labels if n not in kept]
        if gone:
            res.dropped.append(f"term {key} (label {gone[0]} is gone)")
        else:
            out.terms[key] = c = copy.deepcopy(t)
            more = sorted(mentioned_labels(c.text(), out) - set(c.labels))
            if more:  # a new label its text names: more labels to read, fewer roles shown the term
                c.labels += more
                res.notes.append(f"term {key} now also needs {more}: its text names them")
    out.validate()
    return res


def _free(out: Spec, name: str, res: Carried) -> str:
    """A drafted name not already used by a reviewed label."""
    base = name
    while name in out.labels:
        name += "_"
    if name != base:
        res.notes.append(f"{base}: name already used by a reviewed label, drafted as {name}")
    return name


def _renamed(l: Label, name: str) -> Label:
    c = copy.deepcopy(l)
    c.name = name
    return c


def _merge(r: Label, d: Label, t: Table, res: Carried) -> Label:
    """Reviewed label r, checked against drafted label d (or r itself) and its source table t as it is now."""
    m = copy.deepcopy(r)
    cols = set(t.columns)
    if r.valid_from and r.valid_from not in cols:
        m.valid_from = None
        res.notes.append(f"{r.name}: valid_from column {r.valid_from} is gone at the source; versions start at the load")
    m.properties = [p for p in r.properties if p in cols]
    if m.meaning:
        m.meaning.properties = {p: d for p, d in m.meaning.properties.items() if p in m.properties}
    gone = [p for p in r.properties if p not in cols]
    if gone:
        res.notes.append(f"{r.name}: properties {gone} are gone at the source, removed")
    added = [p for p in d.properties if p not in r.properties and p in cols] if d is not r else []
    if added:
        res.notes.append(f"{r.name}: source columns {added} are not properties; add them if they belong in the graph")
    m.readers = [x for x in r.readers if x in t.readers]
    lost = [x for x in r.readers if x not in t.readers]
    if lost:
        res.notes.append(f"{r.name}: readers {lost} no longer have SELECT on {r.table}, removed")
    more = [x for x in t.readers if x not in r.readers]
    if more:
        res.notes.append(f"{r.name}: source readers {more} of {r.table} are not readers; add them if intended")
    return m
