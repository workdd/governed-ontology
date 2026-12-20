"""Measure what `apply --indexes` changes for a reader's queries on a larger synthetic graph.

    python bench/index_effect.py DSN [CUSTOMERS]   # DSN: an empty database with the age extension

Builds customers (row ACL by region) and five orders per customer, applies and loads the
graph, then times the same reader queries before and after indexing id, start_id and end_id.
Prints a Markdown table and writes bench/results/index_effect.json.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from governed_ontology import db, introspect, loader
from governed_ontology.cli import apply_spec
from governed_ontology.spec import RowAcl

SETUP = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'b_sales') THEN CREATE ROLE b_sales NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'b_region_north') THEN CREATE ROLE b_region_north NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'b_reader') THEN
    CREATE ROLE b_reader NOLOGIN IN ROLE b_sales, b_region_north; END IF;
END $$;
DROP SCHEMA IF EXISTS big CASCADE;
CREATE SCHEMA big;
CREATE TABLE big.customers (id int PRIMARY KEY, name text, region text);
CREATE TABLE big.orders (id int PRIMARY KEY, customer_id int REFERENCES big.customers (id), quantity int);
INSERT INTO big.customers SELECT i, 'c' || i, (ARRAY['north', 'south', 'east', 'west'])[1 + i % 4]
  FROM generate_series(1, {n}) i;
INSERT INTO big.orders SELECT i, 1 + i % {n}, i % 7 FROM generate_series(1, {n} * 5) i;
GRANT USAGE ON SCHEMA big TO b_sales;
GRANT SELECT ON big.customers, big.orders TO b_sales;
"""

RUNS = 5


def timed(conn, graph: str, query: str) -> float:
    """Median seconds of a reader's query over RUNS runs."""
    out = []
    for _ in range(RUNS):
        with conn.transaction(), db.as_role(conn, "b_reader"):
            t = time.perf_counter()
            db.cypher(conn, graph, query, ["x"])
            out.append(time.perf_counter() - t)
    return statistics.median(out)


def main() -> None:
    dsn, n = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 20000
    graph = "biggraph"
    with db.connect(dsn) as conn:
        conn.execute(SETUP.replace("{n}", str(n)))
        spec, _ = introspect.draft_spec(introspect.read_tables(conn, "big"), graph, "big")
        spec.labels["Customers"].row_acl = RowAcl(column="region", role="b_region_{value}")
        edge = spec.edges()[0].name
        apply_spec(conn, spec)
        t0 = time.perf_counter()
        loader.load(conn, conn, spec, datetime.now(timezone.utc))
        load_s = time.perf_counter() - t0
        conn.execute("ANALYZE")
        probe = n // 8 * 4  # a customer in the north region, which b_reader may see
        with conn.transaction(), db.as_role(conn, "b_reader"):
            seen = db.cypher(conn, graph, f"MATCH (c:Customers {{id: {probe}}})<-[:{edge}]-(o) RETURN count(o)", ["x"])
        assert str(seen[0][0]) == "5", f"probe customer {probe} should show 5 orders, got {seen}"
        queries = {
            "one customer's orders": f"MATCH (c:Customers {{id: {probe}}})<-[:{edge}]-(o:Orders) RETURN count(o)",
            "orders of visible customers": f"MATCH (o:Orders)-[:{edge}]->(c:Customers) RETURN count(o)",
            "unlabelled one hop": f"MATCH (c:Customers {{id: {probe}}})-[r]-(x) RETURN count(r)",
        }
        before = {k: timed(conn, graph, q) for k, q in queries.items()}
        made = sum(len(db.ensure_indexes(conn, graph, l.name, l.is_edge)) for l in spec.labels.values())
        conn.execute("ANALYZE")
        after = {k: timed(conn, graph, q) for k, q in queries.items()}

    result = {"customers": n, "orders": n * 5, "load_seconds": round(load_s, 1), "indexes": made,
              "runs": RUNS, "median_seconds": {k: {"without": round(before[k], 4), "with": round(after[k], 4)}
                                              for k in queries}}
    out = Path(__file__).parent / "results" / "index_effect.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(f"{n} customers, {n * 5} orders, {made} indexes; median of {RUNS} runs as a row-filtered reader\n")
    print("| Query | Without indexes | With indexes | Speed-up |\n| --- | --- | --- | --- |")
    for k in queries:
        print(f"| {k} | {before[k] * 1000:.0f} ms | {after[k] * 1000:.0f} ms | {before[k] / after[k]:.1f}x |")


if __name__ == "__main__":
    main()
