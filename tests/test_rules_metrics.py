"""Governed business rules and metrics: defined in the reviewed spec, shown and computed per role."""

from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest

from governed_ontology import db, governance, loader
from governed_ontology.cli import apply_spec
from governed_ontology.impact import impact
from governed_ontology.spec import Spec, SpecError, diff

BASE = {
    "graph": "billgraph", "version": 1, "source": {"schema": "billing"},
    "governance": {"approvers": ["ontology_owner"], "min_approvals": 1},
    "labels": {
        "Invoices": {
            "kind": "vertex", "source": {"table": "invoices", "key": ["id"]},
            "properties": ["id", "region", "status", "amount", "currency", "paid_at"],
            "readers": ["biller"], "row_acl": {"column": "region", "role": "bill_{value}"},
        },
    },
    "rules": {
        "paid": {"label": "Invoices", "field": "status", "operator": "eq", "value": "paid",
                 "description": "Settled invoices."},
        "large": {"label": "Invoices", "field": "amount", "operator": "ge", "value": 100},
        "paid_large": {"label": "Invoices", "all": ["paid", "large"]},
    },
    "metrics": {
        "paid_revenue": {"label": "Invoices", "aggregate": "sum", "field": "amount", "filter_rule": "paid",
                         "group_by": ["currency"], "unit_field": "currency", "time_field": "paid_at",
                         "description": "What paid invoices bring in, per currency."},
        "invoice_count": {"label": "Invoices", "aggregate": "count"},
        "monthly_paid": {"label": "Invoices", "aggregate": "sum", "field": "amount", "filter_rule": "paid",
                         "group_by": ["currency"], "unit_field": "currency", "time_field": "paid_at",
                         "time_grain": "month"},
        "weekly_invoices": {"label": "Invoices", "aggregate": "count", "time_field": "paid_at",
                            "time_grain": "week"},
    },
}


def spec_with(**changes) -> Spec:
    import copy
    d = copy.deepcopy(BASE)
    for path, value in changes.items():
        *parents, last = path.split("__")
        node = d
        for p in parents:
            node = node[p]
        if value is None:
            node.pop(last, None)
        else:
            node[last] = value
    return Spec.from_dict(d)


def test_rules_and_metrics_round_trip():
    s = Spec.from_dict(BASE)
    assert Spec.from_yaml(s.to_yaml()).to_dict() == s.to_dict()
    assert s.metrics["paid_revenue"].filter_rule == "paid" and s.rules["paid_large"].all == ["paid", "large"]


@pytest.mark.parametrize("change, message", [
    ({"rules__paid__field": "colour"}, "rule paid: field colour is not a property of Invoices"),
    ({"rules__paid__operator": "like"}, "operator like"),
    ({"rules__paid__value": None}, "needs a value"),
    ({"rules__paid__operator": "in"}, "a non-empty list"),
    ({"rules__large__value": True}, "a number, text or date"),
    ({"rules__paid__label": "Nope"}, "unknown label Nope"),
    ({"rules__large__all": ["paid_large"]}, "cycle"),
    ({"rules__paid_large__all": ["missing"]}, "unknown rule missing"),
    ({"metrics__paid_revenue__aggregate": "median"}, "aggregate median"),
    ({"metrics__paid_revenue__field": None}, "sum needs a field"),
    ({"metrics__paid_revenue__group_by": []}, "unit_field currency must be in group_by"),
    ({"metrics__paid_revenue__filter_rule": "nope"}, "unknown rule nope"),
    ({"metrics__paid_revenue__time_field": "when"}, "time_field when"),
    ({"metrics__monthly_paid__time_grain": "fortnight"}, "time_grain fortnight"),
    ({"metrics__monthly_paid__time_field": None}, "time_grain needs a time_field"),
    ({"metrics__invoice_count__description": "Counts Payments too."}, None),
])
def test_definitions_are_validated(change, message):
    if message is None:
        spec_with(**change)  # a word that names no label is fine
        return
    with pytest.raises(SpecError, match=message):
        spec_with(**change)


def test_rule_on_another_label_cannot_filter_a_metric():
    d = {**BASE, "labels": {**BASE["labels"], "Notes": {
        "kind": "vertex", "source": {"table": "notes", "key": ["id"]}, "properties": ["id", "status"],
        "readers": ["biller"]}}}
    d["rules"] = {**BASE["rules"], "open_note": {"label": "Notes", "field": "status", "operator": "eq", "value": "o"}}
    d["metrics"] = {"x": {"label": "Invoices", "aggregate": "count", "filter_rule": "open_note"}}
    with pytest.raises(SpecError, match="on Notes, not Invoices"):
        Spec.from_dict(d)


def test_diff_shows_definition_changes():
    old = Spec.from_dict(BASE)
    new = spec_with(rules__paid__value="settled", metrics__invoice_count=None, version=2)
    lines = [str(c) for c in diff(old, new)]
    assert any("rule paid" in l and "value" in l for l in lines)
    assert any("metric invoice_count" in l and "removed" in l.lower() for l in lines)


def test_impact_follows_rules_into_metrics():
    r = impact(Spec.from_dict(BASE), "invoices.status")
    targets = {(d["target"], d["kind"]) for d in r["dependencies"]}
    assert ("paid", "rule") in targets and ("paid_revenue", "metric") in targets
    assert ("paid_large", "rule") in targets
    via = {d["target"]: d["via"] for d in r["dependencies"]}
    assert via["paid_revenue"] == "paid"
    assert ("paid_revenue", "metric") in {(d["target"], d["kind"]) for d in impact(Spec.from_dict(BASE),
                                                                                    "invoices.currency")["dependencies"]}


# ---- on a database ------------------------------------------------------------

SOURCE = """
CREATE SCHEMA billing;
CREATE TABLE billing.invoices (id int PRIMARY KEY, region text, status text, amount numeric,
                               currency text, paid_at timestamptz);
INSERT INTO billing.invoices VALUES
  (1, 'north', 'paid',   120.50, 'EUR', '2026-01-05Z'),
  (2, 'north', 'paid',    80.00, 'USD', '2026-01-20Z'),
  (3, 'north', 'unpaid', 300.00, 'EUR', NULL),
  (4, 'south', 'paid',   999.00, 'EUR', '2026-01-07Z'),
  (5, 'north', 'paid',     NULL, 'EUR', '2026-02-02Z'),
  (6, 'north', 'paid',    10.00, 'EUR', '2026-02-10Z');
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'biller') THEN CREATE ROLE biller NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bill_north') THEN CREATE ROLE bill_north NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bill_south') THEN CREATE ROLE bill_south NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ann') THEN CREATE ROLE ann IN ROLE biller, bill_north; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sol') THEN CREATE ROLE sol IN ROLE biller, bill_south; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'outsider') THEN CREATE ROLE outsider; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN CREATE ROLE reviewer; END IF;
END $$;
GRANT USAGE ON SCHEMA billing TO biller;
GRANT SELECT ON billing.invoices TO biller;
"""


@pytest.fixture(params=["age", "postgres"])
def billed(request):
    dsn = request.getfixturevalue("database" if request.param == "age" else "plain_database")
    with db.connect(dsn) as conn:
        conn.execute(SOURCE)
        spec = Spec.from_dict({**BASE, "store": request.param})
        governance.install(conn)
        conn.execute("GRANT ontology_owner TO reviewer")
        governance.propose(conn, spec)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE reviewer")
            governance.approve(conn, spec.graph, spec.version)
        apply_spec(conn, spec)
        governance.record_apply(conn, spec)
        loader.load(conn, conn, spec, datetime(2026, 3, 1, tzinfo=UTC))
    return dsn


def as_role(dsn, role):
    from governed_ontology.mcp_server import Tools
    return Tools(dsn, "billgraph", role_of=lambda: role)


def test_definitions_follow_label_grants(billed):
    ann = as_role(billed, "ann").definitions()
    assert set(ann["rules"]) == {"paid", "large", "paid_large"} and set(ann["metrics"]) == {
        "paid_revenue", "invoice_count", "monthly_paid", "weekly_invoices"}
    assert ann["metrics"]["paid_revenue"]["filter_rule"] == "paid"
    assert as_role(billed, "outsider").definitions() == {"rules": {}, "metrics": {}}


def test_metric_matches_the_same_sql_for_each_role(billed):
    expected = {
        "ann": {("EUR",): (Decimal("130.50"), 3, 1), ("USD",): (Decimal("80.00"), 1, 0)},
        "sol": {("EUR",): (Decimal("999.00"), 1, 0)},
    }
    for role, want in expected.items():
        got = as_role(billed, role).metric("paid_revenue")
        rows = {tuple(r["group"].values()): (Decimal(str(r["value"])), r["rows"], r["null_rows"])
                for r in got["rows"]}
        assert rows == want, role
        region = "north" if role == "ann" else "south"
        with psycopg.connect(billed) as c:  # the authorized SQL a person would write
            sql = {(cur,): (total, n, n - non_null) for cur, total, n, non_null in c.execute(
                "SELECT currency, sum(amount), count(*), count(amount) FROM billing.invoices "
                "WHERE status = 'paid' AND region = %s GROUP BY currency", (region,))}
        assert rows == {k: (Decimal(str(v[0])), v[1], v[2]) for k, v in sql.items()}


def test_metric_time_window_and_as_of(billed):
    ann = as_role(billed, "ann")
    jan = ann.metric("paid_revenue", since="2026-01-01", until="2026-02-01")
    assert {tuple(r["group"].values()): r["rows"] for r in jan["rows"]} == {("EUR",): 1, ("USD",): 1}
    assert ann.metric("invoice_count")["rows"] == [{"group": {}, "value": 5, "rows": 5, "null_rows": 0}]
    assert ann.metric("invoice_count", as_of="2026-02-01")["rows"][0]["value"] == 0  # loaded on March 1
    from governed_ontology.mcp_server import ToolError
    with pytest.raises(ToolError, match="no metric nope"):
        ann.metric("nope")
    with pytest.raises(ToolError, match="no metric paid_revenue"):
        as_role(billed, "outsider").metric("paid_revenue")
    with pytest.raises(ToolError, match="time_field"):
        ann.metric("invoice_count", since="2026-01-01")


def test_metric_is_the_same_over_mcp_cli_and_rest(billed):
    import json
    import threading
    import urllib.request

    from click.testing import CliRunner

    from governed_ontology.api import serve
    from governed_ontology.cli import _with_role, main
    ann_dsn = _with_role(billed, "ann")
    mcp = as_role(billed, "ann").metric("paid_revenue", since="2026-01-01", until="2026-03-01")

    cli = CliRunner().invoke(main, ["metric", "paid_revenue", "--dsn", ann_dsn, "--graph", "billgraph",
                                    "--since", "2026-01-01", "--until", "2026-03-01", "--json"])
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli.output) == mcp
    listed = CliRunner().invoke(main, ["metric", "--list", "--dsn", ann_dsn, "--graph", "billgraph"])
    assert listed.exit_code == 0 and "paid_revenue" in listed.output and "invoice_count" in listed.output
    text = CliRunner().invoke(main, ["metric", "paid_revenue", "--dsn", ann_dsn, "--graph", "billgraph"])
    assert text.exit_code == 0 and "currency=EUR" in text.output and "null_rows" in text.output
    out = CliRunner().invoke(main, ["metric", "paid_revenue", "--dsn", _with_role(billed, "outsider"),
                                    "--graph", "billgraph"])
    assert out.exit_code == 1 and "no metric paid_revenue" in out.output

    server = serve(ann_dsn, "billgraph", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     method="GET" if body is None else "POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        assert call("/v1/definitions") == (200, as_role(billed, "ann").definitions())
        assert call("/v1/metric", {"name": "paid_revenue", "since": "2026-01-01", "until": "2026-03-01"}) == (200, mcp)
        status, body = call("/v1/metric", {"name": "nope"})
        assert status == 400 and "no metric nope" in body["error"]
        status, body = call("/v1/metric", {"name": "paid_revenue", "colour": "red"})
        assert status == 400 and "unknown fields" in body["error"]
    finally:
        server.shutdown()


GRAIN_SQL = """
SELECT date_trunc(%s, paid_at)::date::text, {group} {agg}, count(*), count({field})
FROM billing.invoices WHERE region = 'north' {where} GROUP BY 1 {groupby}"""


def test_time_grain_matches_date_trunc(billed):
    ann = as_role(billed, "ann")
    got = ann.metric("monthly_paid")
    rows = {(r["group"]["period"], r["group"]["currency"]): (r["value"], r["rows"], r["null_rows"])
            for r in got["rows"]}
    assert rows == {("2026-01-01", "EUR"): (120.5, 1, 0), ("2026-01-01", "USD"): (80.0, 1, 0),
                    ("2026-02-01", "EUR"): (10.0, 2, 1)}
    assert got["time_grain"] == "month" and got["no_time_rows"] == 0
    assert [r["group"]["period"] for r in got["rows"]] == sorted(r["group"]["period"] for r in got["rows"])
    with psycopg.connect(billed) as c:
        sql = {(p, cur): (float(v), n, n - nn) for p, cur, v, n, nn in c.execute(GRAIN_SQL.format(
            group="currency,", agg="sum(amount)", field="amount", where="AND status = 'paid' AND paid_at IS NOT NULL",
            groupby=", 2"), ("month",))}
    assert rows == sql

    weekly = ann.metric("weekly_invoices")
    weeks = {r["group"]["period"]: r["value"] for r in weekly["rows"]}
    with psycopg.connect(billed) as c:
        sql = {p: n for p, n, _, _ in c.execute(GRAIN_SQL.format(
            group="", agg="count(*)", field="id", where="AND paid_at IS NOT NULL", groupby=""), ("week",))}
    assert weeks == sql and set(weeks) == {"2026-01-05", "2026-01-19", "2026-02-02", "2026-02-09"}
    assert weekly["no_time_rows"] == 1  # invoice 3 has no paid_at: left out of every week, and counted
    jan = ann.metric("weekly_invoices", since="2026-01-01", until="2026-02-01")
    assert {r["group"]["period"] for r in jan["rows"]} == {"2026-01-05", "2026-01-19"}
    assert ann.metric("paid_revenue")["no_time_rows"] is None  # no grain: nothing is left out for time
