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

    access = got["Access: who sees which orders"]
    assert [r[0] for r in access["sales_north"]] == ["Ada", "Ada"], access
    assert [r[0] for r in access["sales_south"]] == ["Brook", "Cyd"], access
    assert access["finance"] == [], access
    assert "permission denied" in access["support"], access

    valid = got["Valid time: as_of"]
    assert [r[0] for r in valid["sales_north, January"]] == ["Ada", "Cyd"], valid
    assert [r[0] for r in valid["sales_north, February"]] == ["Ada"], valid
    assert [r[0] for r in valid["sales_south, January"]] == ["Brook"], valid
    assert [r[0] for r in valid["sales_south, February"]] == ["Brook", "Cyd"], valid

    known = got["Transaction time: known_at"]
    assert sorted(r[2] for r in known["before the February load"]) == ["100", "102"], known
    assert sorted(r[2] for r in known["now"]) == ["100", "103"], known
    # the drawn graphs agree: who sees which customer, and Cyd's region over time
    def customers(title, label):
        return sorted((v["text"], v["group"]) for v in drawn[title][label]["vertices"] if v["label"] == "Customers")
    assert customers("Access: who sees which orders", "sales_north") == [("Ada", "north")]
    assert [x["label"] for x in drawn["Access: who sees which orders"]["support"]["denied"]] == ["Orders"]
    assert ("Cyd", "north") in customers("Valid time: as_of", "sales_north, January")
    assert ("Cyd", "south") in customers("Valid time: as_of", "sales_south, February")
    print("demo scenarios ok")


if __name__ == "__main__":
    main()
