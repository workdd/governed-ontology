"""What in a spec depends on a source column: mappings, keys, edges, row ACLs, meaning and terms.

Reads the spec only, never source values or the graph. Queries, dashboards and agents outside the
spec are not tracked, and every report says so.
"""

from __future__ import annotations

import re
from typing import Any

from .introspect import Table
from .spec import Label, Spec

NOT_COVERED = [
    "queries outside the spec (agents, dashboards, saved Cypher or SQL) are not tracked",
    "term expressions are matched by property name, not parsed",
]


def _resolve(spec: Spec, change: str, tables: dict[str, Table] | None) -> dict[str, Any]:
    parts = change.split(".")
    if not change or len(parts) > 3 or any(not p for p in parts):
        raise ValueError(f"expected column, table.column or schema.table.column, not {change!r}")
    if len(parts) == 3:
        if parts[0] not in spec.schemas:
            return {"status": "unknown table",
                    "detail": f"the spec reads schema {', '.join(spec.schemas)}, not {parts[0]}"}
        # a table outside the default schema is named schema.table in the spec
        parts = [parts[1] if parts[0] == spec.schema else f"{parts[0]}.{parts[1]}", parts[2]]
    if len(parts) == 1:
        column = parts[0]
        found = sorted({l.table for l in spec.labels.values() if column in _columns(spec, l)}
                       | {t for t, tb in (tables or {}).items() if column in tb.columns})
        if len(found) > 1:
            return {"status": "ambiguous", "candidates": [f"{spec.qualified(t)}.{column}" for t in found]}
        if not found:
            return {"status": "unknown column", "detail": f"no table in the spec reads a column {column}"}
        parts = [found[0], column]
    table, column = parts
    known = {l.table for l in spec.labels.values()} | {e.partition(":")[0] for e in spec.exclude}
    if table not in known and (tables is None or table not in tables):
        return {"status": "unknown table", "detail": f"no label reads {spec.qualified(table)}"}
    if tables is not None and table in tables and column not in tables[table].columns:
        return {"status": "unknown column", "detail": f"{spec.qualified(table)} has no column {column}"}
    return {"status": "ok", "table": table, "column": column}


def _columns(spec: Spec, l: Label) -> set[str]:
    cols = set(l.properties) | set(l.key) | set(l.from_columns) | set(l.to_columns)
    if l.valid_from:
        cols.add(l.valid_from)
    if l.row_acl and l.row_acl.column:
        cols.add(l.row_acl.column)
    for e in spec.edges():  # columns of this table that other labels' edges match
        if e.to_label == l.name:
            cols |= set(e.to_key or l.key)
    return cols


def impact(spec: Spec, change: str, tables: dict[str, Table] | None = None) -> dict[str, Any]:
    """Report what depends on change (column, table.column or schema.table.column), with a reason per step.

    tables, the source tables, lets it tell an unknown column from one no label reads.
    """
    where = _resolve(spec, change, tables)
    report: dict[str, Any] = {"change": change, "not_covered": NOT_COVERED}
    if where["status"] != "ok":
        report.update({k: v for k, v in where.items()})
        report["dependencies"] = []
        return report
    t, c = where["table"], where["column"]
    report["resolved"] = f"{spec.qualified(t)}.{c}"
    deps: list[dict[str, Any]] = []

    def dep(target: str, kind: str, reason: str, via: str | None = None) -> None:
        item = {"target": target, "kind": kind, "reason": reason, "via": via}
        if item not in deps:
            deps.append(item)

    word = re.compile(rf"\.{re.escape(c)}\b")
    for l in spec.labels.values():
        if l.table != t:
            continue
        if c in l.properties:
            prop = f"{l.name}.{c}"
            dep(prop, "property", f"{l.name} copies {t}.{c} into its property {c}")
            if l.meaning and c in l.meaning.properties:
                dep(prop, "meaning", f"the description of {prop} would describe a changed column", via=prop)
            for k, term in sorted(spec.terms.items()):
                if l.name not in term.labels:
                    continue
                if term.expr and word.search(term.expr):
                    dep(k, "term", f"its expression reads .{c} and it reads {l.name}", via=prop)
                else:
                    dep(k, "term (reads the label)",
                        f"it reads {l.name}; its expression does not name {c}: check its definition", via=prop)
        if c in l.key:
            dep(l.name, "vertex key", f"each {l.name} vertex is identified by {t}.{c}: changing it re-creates them")
        if l.valid_from == c:
            dep(l.name, "valid_from", f"{t}.{c} starts each {l.name} version in valid time")
        if l.row_acl and l.row_acl.column == c:
            dep(l.name, "row ACL", f"{t}.{c} names the role that may read each {l.name} row")
            for e in spec.edges():
                if e.to_label != l.name:
                    continue
                for child in spec.labels.values():
                    if child.row_acl and child.row_acl.from_edge == e.name:
                        dep(child.name, "inherited row ACL",
                            f"{child.name} rows take the row ACL of their {l.name} through {e.name}", via=l.name)
        if l.is_edge and c in l.from_columns:
            dep(l.name, "edge endpoint (from)", f"{t}.{c} finds the {l.from_label} each {l.name} edge starts at")
        if l.is_edge and c in l.to_columns:
            dep(l.name, "edge endpoint (to)", f"{t}.{c} finds the {l.to_label} each {l.name} edge ends at")
    for e in spec.edges():  # edges stored elsewhere that match this table's key or to_key
        parent = spec.labels.get(e.to_label or "")
        if parent is not None and parent.table == t and c in (e.to_key or parent.key):
            dep(e.name, "edge endpoint (to)", f"{e.name} edges end at the {parent.name} whose {c} matches",
                via=parent.name if c in parent.key else None)
    labels_here = {l.name for l in spec.labels.values() if l.table == t and c in l.properties}
    hit_rules: dict[str, str | None] = {}
    for k, r in spec.rules.items():
        if r.label in labels_here and r.field == c:
            hit_rules[k] = f"{r.label}.{c}"
            dep(k, "rule", f"rule {k} tests {r.label}.{c} ({r.operator})", via=f"{r.label}.{c}")
    grew = True
    while grew:  # rules that include an affected rule
        grew = False
        for k, r in spec.rules.items():
            if k not in hit_rules and any(x in hit_rules for x in r.all):
                parent = next(x for x in r.all if x in hit_rules)
                hit_rules[k] = parent
                dep(k, "rule", f"rule {k} includes rule {parent}", via=parent)
                grew = True
    for k, m in spec.metrics.items():
        uses = [w for w, f in (("field", m.field), ("time_field", m.time_field), ("unit_field", m.unit_field))
                if f == c and m.label in labels_here]
        uses += ["group_by" for g in m.group_by
                 if (g == c and m.label in labels_here) or g in {f"{x}.{c}" for x in labels_here}]
        if uses:
            dep(k, "metric", f"metric {k} uses {c} as {', '.join(uses)}", via=f"{t}.{c}")
        for r in m.filter_rules:
            if r in hit_rules:
                dep(k, "metric", f"metric {k} is filtered by rule {r}", via=r)
    hit_metrics = {d["target"] for d in deps if d["kind"] == "metric"}
    for k, m in spec.metrics.items():
        if m.derived is not None:
            for i in m.derived["of"]:
                if i in hit_metrics:
                    dep(k, "metric", f"metric {k} is derived from metric {i}", via=i)
    excluded = [x for x in spec.exclude if x == t or (x.partition(":")[0] == t and c in x.partition(":")[2].split(","))]
    if excluded:
        report["excluded"] = excluded
    report["status"] = "dependencies" if deps else "no known dependencies"
    report["dependencies"] = deps
    return report


def render(report: dict[str, Any]) -> str:
    """The report as a tree: each dependency under the one it comes through."""
    head = report.get("resolved") or report["change"]
    lines = [head]
    if report["status"] in ("unknown table", "unknown column", "ambiguous"):
        lines.append(f"  {report['status']}: {report.get('detail') or ', '.join(report.get('candidates', []))}")
        return "\n".join(lines)
    deps = report["dependencies"]
    if not deps:
        lines.append("  no known dependencies in the spec")

    def walk(parent: str | None, depth: int) -> None:
        for d in deps:
            if d["via"] == parent:
                lines.append(f"{'  ' + '   ' * (depth - 1)}-> {d['target']} ({d['kind']}): {d['reason']}")
                if d["target"] != parent:
                    walk(d["target"], depth + 1)

    walk(None, 1)
    for x in report.get("excluded", []):
        lines.append(f"  excluded in the spec: {x}")
    lines.append("not covered: " + "; ".join(report["not_covered"]))
    return "\n".join(lines)
