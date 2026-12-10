"""Show where a row-filtered reader's query spends its time (issue #34).

    python bench/policy_explain.py DSN [CUSTOMERS]   # DSN: a superuser on a database with age

Builds the same graph as bench/index_effect.py with indexes, then prints, as Markdown:
which comparison functions the planner may push below the row policy (LEAKPROOF),
the cost of the row check alone, and EXPLAIN ANALYZE of the reader's queries.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

from governed_ontology import db, introspect, loader
from governed_ontology.cli import apply_spec
from governed_ontology.policy import row_check
from governed_ontology.spec import RowAcl

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from index_effect import SETUP  # noqa: E402

OPERATORS = """
SELECT o.oprname, format_type(o.oprleft, NULL), format_type(o.oprright, NULL), p.proname, p.proleakproof
FROM pg_operator o JOIN pg_proc p ON p.oid = o.oprcode
WHERE o.oprleft IN ('ag_catalog.graphid'::regtype, 'ag_catalog.agtype'::regtype)
  AND o.oprname IN ('=', '@>', '->', '<@')
ORDER BY 1, 2
"""


def explain(conn, graph: str, query: str) -> str:
    with conn.transaction(), db.as_role(conn, "b_reader"):
        rows = conn.execute(
            f"EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT * FROM ag_catalog.cypher('{graph}', $$ {query} $$) AS (x ag_catalog.agtype)"
        ).fetchall()
    return "\n".join(r[0] for r in rows)


def main() -> None:
    dsn, n = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2000
    graph = "biggraph"
    with db.connect(dsn) as conn:
        conn.execute(SETUP.replace("{n}", str(n)))
        spec, _ = introspect.draft_spec(introspect.read_tables(conn, "big"), graph, "big")
        spec.labels["Customers"].row_acl = RowAcl(column="region", role="b_region_{value}")
        edge = spec.edges()[0].name
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, datetime.now(timezone.utc))
        for l in spec.labels.values():
            db.ensure_indexes(conn, graph, l.name, l.is_edge)
        conn.execute("ANALYZE")

        print(f"## {n} customers, {n * 5} orders\n\n### Comparison operators\n")
        print("| op | left | right | function | leakproof |\n| --- | --- | --- | --- | --- |")
        for r in conn.execute(OPERATORS):
            print("| " + " | ".join(str(c) for c in r) + " |")

        print("\n### Row check alone (superuser, no RLS)\n")
        for label in ("Customers", "Orders", edge):
            t = f'{graph}."{label}"'
            base = time.perf_counter()
            conn.execute(f"SELECT count(*) FROM {t}").fetchone()
            plain = time.perf_counter() - base
            rows = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            cost = {}
            for name, cond in (("row_ok()", "governed_ontology.row_ok(properties)"), ("policy expression", row_check())):
                base = time.perf_counter()
                conn.execute(f"SELECT count(*) FROM {t} WHERE {cond}").fetchone()
                cost[name] = f"{(time.perf_counter() - base - plain) / rows * 1e6:.1f} µs a row"
            print(f"- {label}: {rows} rows; " + ", ".join(f"{k} {v}" for k, v in cost.items()))

        probe = n // 8 * 4
        queries = {
            "one customer's orders": f"MATCH (c:Customers {{id: {probe}}})<-[:{edge}]-(o:Orders) RETURN count(o)",
            "orders of visible customers": f"MATCH (o:Orders)-[:{edge}]->(c:Customers) RETURN count(o)",
            "unlabelled one hop": f"MATCH (c:Customers {{id: {probe}}})-[r]-(x) RETURN count(r)",
        }
        for name, q in queries.items():
            print(f"\n### {name}\n\n```\n{explain(conn, graph, q)}\n```")

        # graphid equality cannot fail or reveal anything; once LEAKPROOF, the planner may use it
        # in index scans below the row policy
        conn.execute("ALTER FUNCTION ag_catalog.graphid_eq(ag_catalog.graphid, ag_catalog.graphid) LEAKPROOF")
        for name, q in queries.items():
            print(f"\n### {name}, graphid_eq LEAKPROOF\n\n```\n{explain(conn, graph, q)}\n```")


if __name__ == "__main__":
    main()
