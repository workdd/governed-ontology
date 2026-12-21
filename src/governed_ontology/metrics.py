"""Compute an approved metric as the caller: the database's grants, row-level security and as_of apply.

A metric is one aggregate over one label, optionally filtered by rules, grouped, and cut into periods
of its time_field. With via it joins along edges, so rules and groups may read the labels they reach;
a row whose path the caller cannot see in full is left out, and each row of the metric's label counts
once per group however many paths reach it. Both stores keep each label in a table whose row-level security already applies the
caller's role and as_of, so one SQL statement over that table serves AGE and plain PostgreSQL alike:
properties are jsonb on the plain store and agtype, read as jsonb, on AGE.

Rows whose field is missing are left out of the aggregate and counted in null_rows; with a time_grain,
rows without a readable date are left out of every period and counted in no_time_rows. sum, avg, min and
max read numbers. Dates are cut as written in the graph, in the time zone the loader wrote them in.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg

from . import backend, governance
from .spec import Metric, Rule, SpecError
from .sqltext import qi

_OPS = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
_DATE = r"^\d{4}-\d{2}-\d{2}"


class MetricError(ValueError):
    pass


def _ql(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class _Sql:
    """SQL text for one label's properties, with parameters collected in order."""

    def __init__(self, props: str, params: list[Any] | None = None):
        self.props, self.params = props, ([] if params is None else params)

    def on(self, props: str) -> _Sql:
        """The same statement, for another label's properties."""
        return _Sql(props, self.params)

    def text(self, field: str) -> str:
        return f"({self.props} ->> {_ql(field)})"

    def json(self, field: str) -> str:
        return f"({self.props} -> {_ql(field)})"

    def num(self, field: str) -> str:
        return f"{self.text(field)}::numeric"

    def param(self, v: Any) -> str:
        self.params.append(v)
        return "%s"

    def rule(self, r: Rule, rules: dict[str, Rule]) -> list[str]:
        out: list[str] = []
        if r.field is not None:
            if r.operator == "is_null":
                out.append(f"{self.text(r.field)} IS NULL")
            elif r.operator == "not_null":
                out.append(f"{self.text(r.field)} IS NOT NULL")
            elif r.operator in ("in", "not_in"):
                numeric = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in r.value)
                expr = self.num(r.field) if numeric else self.text(r.field)
                values = list(r.value) if numeric else [str(v) for v in r.value]
                arr = f"{self.param(values)}::{'numeric' if numeric else 'text'}[]"
                out.append(f"{'' if r.operator == 'in' else 'NOT '}({expr} = ANY({arr}))")
            elif isinstance(r.value, bool):
                out.append(f"{self.json(r.field)} {_OPS[r.operator]} {self.param(psycopg.types.json.Jsonb(r.value))}")
            elif isinstance(r.value, (int, float)):
                out.append(f"{self.num(r.field)} {_OPS[r.operator]} {self.param(r.value)}")
            else:
                out.append(f"{self.text(r.field)} {_OPS[r.operator]} {self.param(str(r.value))}")
        for k in r.all:
            out += self.rule(rules[k], rules)
        return out

    def period(self, field: str, grain: str) -> str:
        t = self.text(field)
        return f"(CASE WHEN {t} ~ {_ql(_DATE)} THEN date_trunc({_ql(grain)}, left({t}, 10)::date)::date::text END)"

    def aggregate(self, m: Metric) -> tuple[str, str]:
        """The aggregate and the count of rows that have its field."""
        if m.field is None:
            return "count(*)", "count(*)"
        f = m.field
        agg = {"count": f"count({self.json(f)})", "count_distinct": f"count(DISTINCT {self.json(f)})",
               "sum": f"sum({self.num(f)})", "avg": f"avg({self.num(f)})", "min": f"min({self.num(f)})",
               "max": f"max({self.num(f)})"}[m.aggregate]
        return agg, f"count({self.json(f)})"


def _props(store: str, alias: str) -> str:
    return f"{alias}.properties" if store == "postgres" else f"({alias}.properties::text::jsonb)"


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return int(v) if "." not in str(v) and "E" not in str(v) else float(v)
    return v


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
    g = qi(graph)
    # the metric's label is n; each label reached along via is v1, v2, ... through edges e1, e2, ...
    alias, joins, here = {m.label: "n"}, [], "n"
    if m.via:
        try:
            path = governance.readable_spec(conn, graph).metric_path(m)
        except SpecError as e:
            raise MetricError(f"metric {key}: {e}") from e
        for i, (e, _, reached, forward) in enumerate(path, 1):
            near, far = ("start_id", "end_id") if forward else ("end_id", "start_id")
            joins.append(f"JOIN {g}.{qi(e)} e{i} ON e{i}.{near} = {here}.id "
                         f"JOIN {g}.{qi(reached)} v{i} ON v{i}.id = e{i}.{far}")
            alias[reached], here = f"v{i}", f"v{i}"
    base = _Sql(_props(b.name, "n"))

    def on(label: str) -> _Sql:
        return base.on(_props(b.name, alias[label]))
    keys = (["period"] if m.time_grain else []) + list(m.group_by)
    cols = ([base.period(m.time_field, m.time_grain)] if m.time_grain else []) + [
        on(x.partition(".")[0]).text(x.partition(".")[2]) if "." in x else base.text(x) for x in m.group_by]
    conds: list[str] = []
    for k in m.filter_rules:
        conds += on(rules[k].label).rule(rules[k], rules)
    if since:
        conds.append(f"{base.text(m.time_field)} >= {base.param(since)}")
    if until:
        conds.append(f"{base.text(m.time_field)} < {base.param(until)}")
    where = f" WHERE {' AND '.join(conds)}" if conds else ""
    group = f" GROUP BY {', '.join(str(i + 1) for i in range(len(cols)))}" if cols else ""
    if m.via:  # one row per row of the metric's label and group, however many paths reach it
        inner = ", ".join(["n.id AS _row", *(f"{c} AS g{i}" for i, c in enumerate(cols)), f"{base.props} AS p"])
        q = _Sql("j.p", base.params)
        agg, present = q.aggregate(m)
        sql = (f"SELECT {', '.join([*(f'g{i}' for i in range(len(cols))), agg, 'count(*)', present])} FROM "
               f"(SELECT DISTINCT {inner} FROM {g}.{qi(m.label)} n {' '.join(joins)}{where}) j{group}")
        params = q.params
    else:
        agg, present = base.aggregate(m)
        sql = f"SELECT {', '.join([*cols, agg, 'count(*)', present])} FROM {g}.{qi(m.label)} n{where}{group}"
        params = base.params
    try:
        with b._reading(None, as_of, known_at) as c:
            raw = c.execute(sql, params).fetchall()
    except backend.PermissionDenied as e:
        raise MetricError(f"permission denied: {e}") from e
    except backend.QueryError as e:
        raise MetricError(f"metric {key} could not be computed: {e}") from e
    rows, no_time = [], 0
    for r in raw:
        group = dict(zip(keys, r[:len(keys)]))
        value, n, have = r[len(keys):]
        if m.time_grain and group["period"] is None:
            no_time += int(n)
            continue
        rows.append({"group": group, "value": _plain(value), "rows": int(n), "null_rows": int(n) - int(have)})
    rows.sort(key=lambda x: [("" if v is None else str(v)) for v in x["group"].values()])
    return {"metric": key, "label": m.label, "aggregate": m.aggregate, "field": m.field,
            "filter_rule": m.filter_rule, "unit_field": m.unit_field, "time_grain": m.time_grain,
            "as_of": as_of or known_at or "now", "since": since, "until": until,
            "no_time_rows": no_time if m.time_grain else None, "rows": rows}
