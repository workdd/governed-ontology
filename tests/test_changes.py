"""What changed between two instants, as a role may see it."""

import json
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner
from test_past_access import MID, T, prepare, shop  # noqa: F401

from governed_ontology import changes, db, instants, loader, prune
from governed_ontology.cli import apply_spec, main


def between(conn, role, a, b, **kw):
    if role is None:
        return changes.compare(conn, "shopgraph", a, b, **kw)
    with conn.transaction(), db.as_role(conn, role):
        return changes.compare(conn, "shopgraph", a, b, **kw)


def pk(key):
    return key and key.strip("[]")  # a key is stored as a JSON list of its columns


def brief(out, label=None):
    return sorted((x["change"], x["label"], pk(x["key"])) for x in out["changes"] if label in (None, x["label"]))


@pytest.fixture
def moved(shop):  # noqa: F811
    """January; in February Cyd goes south, Ada is renamed, order 100 goes to Brook, 102 goes and 103 comes; March: nothing."""
    conn, store = shop
    spec = prepare(conn, store)
    loader.load(conn, conn, spec, T[0])
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3; UPDATE shop.customers SET name = 'Ada L' WHERE id = 1;"
                 "UPDATE shop.orders SET customer_id = 2 WHERE id = 100; DELETE FROM shop.payments WHERE order_id = 102;"
                 "DELETE FROM shop.orders WHERE id = 102; INSERT INTO shop.orders VALUES (103, 1, 10, 2)")
    loader.load(conn, conn, spec, T[1])
    loader.load(conn, conn, spec, T[2])
    return conn, spec


def test_added_removed_and_changed_rows_and_relations(moved):
    conn, _ = moved
    for role in ("all_regions", None):  # the owner, whom row-level security does not filter, too
        out = between(conn, role, MID[0], MID[1])
        assert brief(out, "Customers") == [("changed", "Customers", "1"), ("changed", "Customers", "3")]
        assert brief(out, "Orders") == [("added", "Orders", "103"), ("changed", "Orders", "100"), ("removed", "Orders", "102")]
        fields = {pk(x["key"]): x["fields"] for x in out["changes"] if x["label"] == "Customers"}
        assert fields == {"1": {"name": ["Ada", "Ada L"]}, "3": {"region": ["north", "south"]}}
        edges = {(x["change"], pk(x["from"][1]), pk(x["to"][1]), pk((x.get("was_to") or [None, None])[1]))
                 for x in out["changes"] if x["label"] == "ORDERS_CUSTOMER"}
        # a relation is its two ends, so order 100 loses one and gains one; one that only follows a new
        # version of its end is no change
        assert edges == {("removed", "100", "1", None), ("added", "100", "2", None),
                         ("removed", "102", "3", None), ("added", "103", "1", None)}
        back = between(conn, role, MID[1], MID[0])
        assert ("added", "Orders", "102") in brief(back) and ("removed", "Orders", "103") in brief(back)
        same = between(conn, role, MID[1], MID[2])
        assert same["labels"] == {} and same["changes"] == []


def test_an_edge_with_the_same_key_and_another_end_is_changed(moved):
    """As when the unique value an edge refers to moved to another row."""
    conn, _ = moved
    key = "[100]->[1]"
    kind = conn.execute("SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attname = 'properties' "
                        "AND attrelid = 'shopgraph.\"ORDERS_CUSTOMER\"'::regclass").fetchone()[0]
    conn.execute(f'UPDATE shopgraph."ORDERS_CUSTOMER" SET properties = replace(properties::text, %s, %s)::{kind}',
                 ("[100]->[2]", key))
    out = between(conn, "all_regions", MID[0], MID[1])
    x, = (x for x in out["changes"] if x["key"] == key)
    assert (x["change"], x["was_to"], x["to"]) == ("changed", ["Customers", "[1]"], ["Customers", "[2]"])
    assert "was [100] to [1]" in changes.render(out)


def test_a_role_learns_only_what_it_may_see_at_each_instant(moved):
    conn, spec = moved
    south = between(conn, "sales_south", MID[0], MID[1])
    assert brief(south, "Customers") == [("added", "Customers", "3")]  # not that Cyd was in the north
    assert "north" not in json.dumps(south)
    north = between(conn, "sales_north", MID[0], MID[1])
    assert brief(north, "Customers") == [("changed", "Customers", "1")]  # Cyd left: not even in the past
    assert "Cyd" not in json.dumps(north)
    assert "Payments" not in north["labels"]

    spec.labels["Payments"].readers.append("sales")
    spec.labels["PAYMENTS_ORDER"].readers.append("sales")
    apply_spec(conn, spec)
    conn.execute("UPDATE shop.products SET price = price + 1")
    loader.load(conn, conn, spec, T[3])
    now = between(conn, "sales_north", MID[1], MID[3])
    assert now["not_compared"] == ["PAYMENTS_ORDER", "Payments"] and set(now["labels"]) == {"Products"}
    with pytest.raises(instants.InstantError, match="no label"):
        between(conn, "support", MID[1], MID[3], labels=["Payments"])


def test_limits_tags_warnings_and_the_command(moved):
    conn, _ = moved
    few = between(conn, None, MID[0], MID[1], limit=1)
    assert len(few["changes"]) == 1 and few["truncated"] and sum(few["labels"]["Customers"][k] for k in ("changed", "added")) == 2
    instants.add_tag(conn, "shopgraph", "start", MID[0])
    dsn = conn.info.dsn + " password=test"

    def run(*args, code=0):
        r = CliRunner().invoke(main, ["changes", "--graph", "shopgraph", "--dsn", dsn, *args])
        assert r.exit_code == code, r.output
        return r.output
    text = run("--from", "start", "--to", "2026-02-10", "--label", "Customers")
    assert "Customers: 2 changed" in text and "~ [3] Cyd  region: north -> south" in text and "Orders" not in text
    assert json.loads(run("--from", "start", "--json"))["labels"]["Customers"]["changed"] == 2  # up to now
    assert "name of a tag" in run("--from", "nowhere", code=1)
    instants.drop_tag(conn, "shopgraph", "start")
    prune.prune(conn, "shopgraph", datetime(2026, 2, 1, tzinfo=UTC), apply=True)
    assert "warning: prune deleted versions" in run("--from", "2026-01-10")
