"""Check that the demo's scenarios show what their descriptions say (run by CI after demo.sh).

    python examples/shop/check_demo.py DSN demo-scenarios.json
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
    assert names(region, "sales_north, January") == ["Ada", "Cyd"]
    assert names(region, "sales_north, February") == ["Ada"]
    assert names(region, "sales_south, January") == ["Brook"]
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
    assert got[known]["before the February load"] == [("Ada", "north", "100"), ("Cyd", "north", "102")], got[known]
    assert got[known]["before the April load"] == [("Ada", "north", "100"), ("Ada", "north", "103")], got[known]
    assert got[known]["now"] == [("Ada L.", "north", "100"), ("Ada L.", "north", "103")], got[known]

    # the drawn graphs agree: who sees which customer, and Cyd's region over time
    def customers(title, label):
        return sorted((v["text"], v["group"]) for v in drawn[title][label]["vertices"] if v["label"] == "Customers")
    assert customers("Access: who sees which orders", "sales_north") == [("Ada L.", "north")]
    assert [x["label"] for x in drawn["Access: who sees which orders"]["support"]["denied"]] == ["Orders"]
    assert ("Cyd", "north") in customers(region, "sales_north, January")
    assert ("Cyd", "south") in customers(region, "sales_south, February")
    print("demo scenarios ok")


if __name__ == "__main__":
    main()
