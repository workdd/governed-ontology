"""Check that the notes demo's scenarios show what their descriptions say (run by CI after demo.sh).

    python examples/notes/check_demo.py DSN demo-scenarios.json
"""

import sys

from governed_ontology.dashboard import Data, load_scenarios


def main() -> None:
    dsn, path = sys.argv[1], sys.argv[2]
    d = Data(dsn, "notegraph")
    got = {}
    for sc in load_scenarios(path):
        runs = d.compare(sc["cypher"], sc["columns"], sc["runs"], sc["labels"])["runs"]
        got[sc["title"]] = {r["label"]: r.get("error") or [tuple(str(v).strip('"') for v in row.values()) for row in r["rows"]]
                            for r in runs}
    for title, runs in got.items():
        print(title)
        for label, res in runs.items():
            print(f"  {label}: {res}")

    def titles(title, label):
        return sorted({r[0] for r in got[title][label]})

    access = "Access: what a retrieval for 'tide' returns"
    assert titles(access, "ana (Atlas)") == \
        ["Field trip budget", "Reading list for the winter", "Tide tables, draft"], got[access]
    assert titles(access, "ben (Beacon)") == ["Reading list for the winter", "Tide tables, draft"], got[access]
    assert titles(access, "cy (no team)") == titles(access, "ben (Beacon)"), got[access]

    shared = "Inherited access follows the note over time"
    assert titles(shared, "ben, January") == ["Reading list for the winter"], got[shared]
    assert titles(shared, "ben, February") == ["Reading list for the winter", "Tide tables, draft"], got[shared]

    edited = "Valid time: an edited passage"
    body = {label: dict(rows).get("21") for label, rows in got[edited].items()}
    assert body["ana, February"].startswith("We keep 15 percent"), body
    assert body["ana, March"].startswith("We keep 20 percent"), body
    assert body["ben, March"] is None, body
    print("notes demo scenarios ok")


if __name__ == "__main__":
    main()
