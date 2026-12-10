"""Check that the demo's scenarios show what their descriptions say (run by CI after demo.sh).

    python examples/shop/check_demo.py DSN demo-scenarios.json
"""

import sys

from governed_ontology.dashboard import Data, load_scenarios


def main() -> None:
    dsn, path = sys.argv[1], sys.argv[2]
    d = Data(dsn, "shopgraph")
    got = {}
    for sc in load_scenarios(path):
        runs = d.compare(sc["cypher"], sc["columns"], sc["runs"])["runs"]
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
    print("demo scenarios ok")


if __name__ == "__main__":
    main()
