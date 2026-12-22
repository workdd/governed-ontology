"""Check that the demo's scenarios show what their descriptions say, and that terms follow access (run by CI after demo.sh).

    python demos/shop/check_demo.py DSN demo-scenarios.json
"""

import sys

from governed_ontology.dashboard import Data, load_scenarios


def main() -> None:
    dsn, path = sys.argv[1], sys.argv[2]
    d = Data(dsn, "shopgraph")
    got, drawn = {}, {}
    for sc in load_scenarios(path):
        runs = d.compare(sc["cypher"], sc["columns"], sc["runs"], sc["labels"])["runs"]
        drawn[sc["title"]] = {r["label"]: r["graph"] for r in runs}
        got[sc["title"]] = {r["label"]: r.get("error") or sorted(tuple(str(v) for v in row.values()) for row in r["rows"])
                            for r in runs}
    for title, runs in got.items():
        print(title)
        for label, res in runs.items():
            print(f"  {label}: {res}")

    def names(title, label, col=0):
        return [r[col] for r in got[title][label]]

    access = got["Access: who sees which orders"]
    assert names("Access: who sees which orders", "sales_north") == ["Ada L.", "Ada L."], access
    assert names("Access: who sees which orders", "sales_south") == ["Cyd"], access
    assert access["finance"] == [], access
    assert "permission denied" in access["support"], access

    region = "Valid time: a customer changes region"
    assert names(region, "sales_north, January") == ["Ada"]  # Cyd was in the north then, not now
    assert names(region, "sales_south, January") == ["Brook"]  # and is in the south now, not then
    assert names(region, "sales_all, January") == ["Ada", "Brook", "Cyd"]
    assert names(region, "sales_south, February") == ["Brook", "Cyd"]

    months = "Valid time: one role, four months"
    assert [names(months, m, 2) for m in ("January", "February", "March", "April")] == \
        [["101"], ["101", "102"], ["102"], ["102"]], got[months]

    deleted = "Valid time: a deleted row stays in the past"
    assert names(deleted, "finance, February") == ["100", "101"], got[deleted]
    assert names(deleted, "finance, March") == ["100"], got[deleted]

    renamed = "Valid time: a property changes"
    assert set(names(renamed, "sales_north, March")) == {"Ada"}, got[renamed]
    assert set(names(renamed, "sales_north, April")) == {"Ada L."}, got[renamed]

    known = "Transaction time: what a report showed"
    assert got[known]["before the February load"] == [("Ada", "north", "100")], got[known]
    assert got[known]["before the April load"] == [("Ada", "north", "100"), ("Ada", "north", "103")], got[known]
    assert got[known]["now"] == [("Ada L.", "north", "100"), ("Ada L.", "north", "103")], got[known]

    # the drawn graphs agree: who sees which customer, and Cyd's region over time
    def customers(title, label):
        return sorted((v["text"], v["group"]) for v in drawn[title][label]["vertices"] if v["label"] == "Customers")
    assert customers("Access: who sees which orders", "sales_north") == [("Ada L.", "north")]
    assert [x["label"] for x in drawn["Access: who sees which orders"]["support"]["denied"]] == ["Orders"]
    assert ("Cyd", "north") in customers(region, "sales_all, January")
    assert ("Cyd", "south") in customers(region, "sales_south, February")

    # the timeline: four loads, the approval, the apply and the tag; opening the tag shows January's graph
    line = d.timeline("sales_all")["events"]
    assert sorted(e["kind"] for e in line) == ["applied", "approved", "load", "load", "load", "load", "tag"], line
    tag = next(e for e in line if e["kind"] == "tag")
    assert tag["name"] == "january-close" and all(e["whole"] for e in line), line
    january = d.graph_at("sales_all", tag["as_of"])["graph"]
    assert ("Cyd", "north") in [(v["text"], v["group"]) for v in january["vertices"]], january

    # between January's close and April's load: Cyd moved, Ada was renamed, order 103 came and 101 went
    april = next(e["as_of"] for e in line if e["kind"] == "load")
    moved = d.changes(tag["as_of"], april, "sales_all")
    seen = {(x["change"], x["label"], x["key"]) for x in moved["changes"] if x["kind"] == "vertex"}
    assert seen == {("changed", "Customers", "[1]"), ("changed", "Customers", "[3]"), ("added", "Orders", "[103]"),
                    ("removed", "Orders", "[101]")}, moved
    # sales_south never learns where Cyd was before
    south = [x for x in d.changes(tag["as_of"], april, "sales_south")["changes"] if x["label"] == "Customers"]
    assert [(x["change"], x["text"]) for x in south] == [("added", "Cyd")] and "north" not in str(south), south

    # meaning and terms follow access: a role gets a term only when it can read every label the term reads
    import psycopg
    with psycopg.connect(dsn) as conn:
        def terms(role):
            return sorted(conn.execute("SELECT governed_ontology.terms_for('shopgraph', %s)", (role,)).fetchone()[0])

        def described(role):
            shapes = conn.execute("SELECT governed_ontology.label_shapes_for('shopgraph', %s)", (role,)).fetchone()[0]
            return sorted(n for n, l in shapes.items() if l.get("meaning"))
        assert terms("sales") == ["average_rating", "units_sold"], terms("sales")
        assert terms("finance") == ["paid_orders", "units_sold"], terms("finance")
        assert terms("support") == ["average_rating"], terms("support")
        assert described("support") == ["Customers", "Products", "Reviews"], described("support")
        assert "Payments" in described("finance") and "Payments" not in described("sales")
    print("demo scenarios ok")


if __name__ == "__main__":
    main()
