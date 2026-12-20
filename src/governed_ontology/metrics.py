"""Compute an approved metric as the caller: the database's grants, row-level security and as_of apply.

A metric is one aggregate over one label, optionally filtered by a rule and grouped. On AGE it runs as
Cypher, on the plain store as SQL; both read only rows the caller may see. Rows whose field is missing
are left out of the aggregate and counted in null_rows; sum, avg, min and max read numbers.
"""

from __future__ import annotations

import re
from typing import Any

import psycopg

from . import backend, governance
from .spec import Metric, Rule
from .sqltext import qi

_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class MetricError(ValueError):
    pass


def _cy_lit(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _cy_prop(name: str) -> str:
    return f"n.{name}" if _PLAIN.match(name) else "n.`" + name.replace("`", "``") + "`"


_CY_OPS = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}


def _cypher_cond(r: Rule, rules: dict[str, Rule]) -> list[str]:
    out: list[str] = []
    if r.field is not None:
        p = _cy_prop(r.field)
        if r.operator == "is_null":
            out.append(f"{p} IS NULL")
        elif r.operator == "not_null":
            out.append(f"{p} IS NOT NULL")
        elif r.operator in ("in", "not_in"):
            items = "[" + ", ".join(_cy_lit(v) for v in r.value) + "]"
            out.append(f"{p} IN {items}" if r.operator == "in" else f"NOT ({p} IN {items})")
        else:
            out.append(f"{p} {_CY_OPS[r.operator]} {_cy_lit(r.value)}")
    for k in r.all:
        out += _cypher_cond(rules[k], rules)
    return out


def _sql_value(field: str, v: Any) -> tuple[str, Any]:
    """SQL text comparing a jsonb property with v, as a number, boolean or text, and the parameter."""
    if isinstance(v, bool):
        return f"(properties -> {_ql(field)})", psycopg.types.json.Jsonb(v)
    if isinstance(v, (int, float)):
        return f"(properties ->> {_ql(field)})::numeric", v
    return f"(properties ->> {_ql(field)})", str(v)


def _ql(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _sql_cond(r: Rule, rules: dict[str, Rule], params: list[Any]) -> list[str]:
    out: list[str] = []
    if r.field is not None:
        text = f"(properties ->> {_ql(r.field)})"
        if r.operator == "is_null":
            out.append(f"{text} IS NULL")
        elif r.operator == "not_null":
            out.append(f"{text} IS NOT NULL")
        elif r.operator in ("in", "not_in"):
            numeric = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in r.value)
            expr = f"{text}::numeric" if numeric else text
            params.append(list(r.value) if numeric else [str(v) for v in r.value])
            cast = "numeric[]" if numeric else "text[]"
            out.append(f"{'' if r.operator == 'in' else 'NOT '}({expr} = ANY(%s::{cast}))")
        else:
            expr, value = _sql_value(r.field, r.value)
            params.append(value)
            out.append(f"{expr} {_CY_OPS[r.operator]} %s")
    for k in r.all:
        out += _sql_cond(rules[k], rules, params)
    return out


def evaluate(conn: psycopg.Connection, graph: str, key: str, *, as_of: str | None = None,
             known_at: str | None = None, since: str | None = None, until: str | None = None) -> dict[str, Any]:
    """The metric's value per group, as the current role; since and until bound its time_field."""
    defs = governance.definitions(conn, graph)
    if key not in defs["metrics"]:
        raise MetricError(f"no metric {key} on a label this role may read")
    m = Metric.from_dict(key, defs["metrics"][key])
    rules = {k: Rule.from_dict(k, d) for k, d in defs["rules"].items()}
    if (since or until) and not m.time_field:
        raise MetricError(f"metric {key} has no time_field; since and until need one")
    b = backend.for_connection(conn, graph)
    groups = list(m.group_by)
    if b.name == "age":
        conds = _cypher_cond(rules[m.filter_rule], rules) if m.filter_rule else []
        if since:
            conds.append(f"{_cy_prop(m.time_field)} >= {_cy_lit(since)}")
        if until:
            conds.append(f"{_cy_prop(m.time_field)} < {_cy_lit(until)}")
        f = _cy_prop(m.field) if m.field else None
        agg = {"count": "count(*)" if f is None else f"count({f})", "count_distinct": f"count(DISTINCT {f})",
               "sum": f"sum({f})", "avg": f"avg({f})", "min": f"min({f})", "max": f"max({f})"}[m.aggregate]
        ret = [_cy_prop(g) for g in groups] + [agg, "count(*)", f"count({f})" if f else "count(*)"]
        label = m.label if _PLAIN.match(m.label) else "`" + m.label.replace("`", "``") + "`"
        cypher = f"MATCH (n:{label})" + (f" WHERE {' AND '.join(conds)}" if conds else "") + \
            " RETURN " + ", ".join(ret)
        cols = [f"g{i}" for i in range(len(groups))] + ["value", "n_rows", "n_present"]
        try:
            raw = b.query(cypher, cols, graph=graph, as_of=as_of, known_at=known_at)
        except backend.PermissionDenied as e:
            raise MetricError(f"permission denied: {e}") from e
        from .mcp_server import _agtype
        raw = [[_agtype(v) for v in r] for r in raw]
    else:
        params: list[Any] = []
        conds = _sql_cond(rules[m.filter_rule], rules, params) if m.filter_rule else []
        if since:
            conds.append(f"(properties ->> {_ql(m.time_field)}) >= %s")
            params.append(since)
        if until:
            conds.append(f"(properties ->> {_ql(m.time_field)}) < %s")
            params.append(until)
        f = m.field
        num = f"(properties ->> {_ql(f)})::numeric" if f else None
        agg = {"count": "count(*)" if f is None else f"count(properties -> {_ql(f)})",
               "count_distinct": f"count(DISTINCT properties -> {_ql(f or '')})",
               "sum": f"sum({num})", "avg": f"avg({num})", "min": f"min({num})", "max": f"max({num})"}[m.aggregate]
        present = f"count(properties -> {_ql(f)})" if f else "count(*)"
        gcols = [f"(properties ->> {_ql(g)})" for g in groups]
        sql = (f"SELECT {', '.join([*gcols, agg, 'count(*)', present])} FROM {qi(graph)}.{qi(m.label)}"
               + (f" WHERE {' AND '.join(conds)}" if conds else "")
               + (f" GROUP BY {', '.join(str(i + 1) for i in range(len(gcols)))}" if gcols else ""))
        try:
            with b._reading(None, as_of, known_at) as c:
                raw = [list(r) for r in c.execute(sql, params).fetchall()]
        except backend.PermissionDenied as e:
            raise MetricError(f"permission denied: {e}") from e
        raw = [[float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, (int, float)) else v for v in r]
               for r in raw]
    rows = []
    for r in raw:
        g = dict(zip(groups, r[:len(groups)]))
        value, n, present = r[len(groups):]
        rows.append({"group": g, "value": value, "rows": int(n), "null_rows": int(n) - int(present)})
    rows.sort(key=lambda x: [str(v) for v in x["group"].values()])
    return {"metric": key, "label": m.label, "aggregate": m.aggregate, "field": m.field,
            "filter_rule": m.filter_rule, "unit_field": m.unit_field, "as_of": as_of or known_at or "now",
            "since": since, "until": until, "rows": rows}
