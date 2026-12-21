"""Run one Cypher query on a neo4j- or memgraph-store graph as a PostgreSQL role, the way MCP and the API do.

    python demos/neo4j/ask.py ROLE "MATCH (c:Customers) RETURN c.name" [--columns 1] [--as-of TIME]

Prints one row per line, values joined by |, or "refused: <reason>" when the store refuses the read.
ROLE "-" reads as the DSN's own login (a superuser sees everything, current and closed versions).
"""

import argparse
import json
import os

from governed_ontology import backend, db

p = argparse.ArgumentParser()
p.add_argument("role")
p.add_argument("cypher")
p.add_argument("--columns", type=int, default=1, help="how many values the query returns per row")
p.add_argument("--graph", default="shopgraph")
p.add_argument("--as-of")
a = p.parse_args()

with db.connect(os.environ["ONTOLOGY_DSN"]) as conn:
    b = backend.for_connection(conn, a.graph)
    try:
        rows = b.query(a.cypher, [f"c{i}" for i in range(a.columns)], graph=a.graph,
                       role=None if a.role == "-" else a.role, as_of=a.as_of)
    except (backend.PermissionDenied, backend.QueryError) as e:
        print(f"refused: {e}")
        raise SystemExit(0) from None
for r in rows:
    print("|".join(str(json.loads(v)) for v in r))
