"""Load and query timings at growing sizes, on the synthetic shop schema.

For each size N (orders), a fresh database gets the shop tables from examples/shop/source.sql,
filled with generated rows: N orders, N/10 customers in two regions, 1,000 products, 0.8 N
payments and N/2 reviews. All data is made up. Then, with examples/shop/ontology.yaml applied:

  load_first     the first load
  load_same      a load with nothing changed
  load_changed   a load after 1% of orders and 0.1% of customers changed
  queries        median of 20 runs each, as the database owner and as sales_north (RLS),
                 now and as of the first load
  prune          deleting the versions closed by load_changed

    uv run python bench/scale/run_scale.py ADMIN_DSN_WITHOUT_DBNAME OUT_DIR [--indexes] N [N ...]

--indexes applies the spec with `apply --indexes` (indexes on the id columns the policy looks up).

The database server should be a scratch one: each size creates and keeps a database scale_N.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from governed_ontology import db, loader
from governed_ontology.cli import apply_spec
from governed_ontology.prune import prune
from governed_ontology.spec import Spec

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "examples/shop/source.sql").read_text(encoding="utf-8")
SPEC = ROOT / "examples/shop/ontology.yaml"
RUNS = 20

FILL = """
TRUNCATE shop.payments, shop.reviews, shop.orders, shop.customers, shop.products;
INSERT INTO shop.products SELECT i, 'product ' || i, (i % 97) + 0.5 FROM generate_series(1, 1000) i;
INSERT INTO shop.customers SELECT i, 'customer ' || i, CASE WHEN i % 2 = 0 THEN 'north' ELSE 'south' END,
       'c' || i || '@example.com' FROM generate_series(1, greatest({n} / 10, 1)) i;
INSERT INTO shop.orders SELECT i, 1 + ((i::bigint * 7919) % greatest({n} / 10, 1))::int, 1 + i % 1000, 1 + i % 5
       FROM generate_series(1, {n}) i;
INSERT INTO shop.payments SELECT i, i, lpad((i % 10000)::text, 4, '0') FROM generate_series(1, ({n} * 4) / 5) i;
INSERT INTO shop.reviews SELECT i, 1 + i % 1000, 1 + i % greatest({n} / 10, 1), 1 + i % 5
       FROM generate_series(1, {n} / 2) i;
ANALYZE;
"""

CHANGE = """
UPDATE shop.orders SET quantity = quantity + 1 WHERE id % 100 = 0;
UPDATE shop.customers SET name = name || ' (renamed)' WHERE id % 1000 = 0;
ANALYZE;
"""

QUERIES = {
    "count orders": ("MATCH (o:Orders) RETURN count(o)", ["n"]),
    "one order's customer": ("MATCH (o:Orders {id: 4242})-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name", ["name"]),
    "customers in a region": ("MATCH (c:Customers) WHERE c.region = 'north' RETURN count(c)", ["n"]),
}


def timed(fn):
    t = time.perf_counter()
    out = fn()
    return round(time.perf_counter() - t, 3), out


def median_ms(conn, graph, query, cols, role=None, as_of=None) -> float:
    times = []
    for _ in range(RUNS):
        t = time.perf_counter()
        if role:
            with conn.transaction(), db.as_role(conn, role, as_of):
                db.cypher(conn, graph, query, cols)
        else:
            db.cypher(conn, graph, query, cols)
        times.append((time.perf_counter() - t) * 1000)
    return round(statistics.median(times), 2)


def one(admin: str, n: int, indexes: bool = False) -> dict:
    name = f"scale_{n}"
    with psycopg.connect(f"{admin}/postgres", autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {name}")
    dsn = f"{admin}/{name}"
    res: dict = {"n": n, "indexes": indexes}
    with db.connect(dsn) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS age")
        db.prepare(conn)
        conn.execute(SOURCE)
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_north') THEN "
                     "CREATE ROLE sales_north NOLOGIN IN ROLE sales, region_north; END IF; END $$")
        res["fill_s"], _ = timed(lambda: conn.execute(FILL.format(n=n)))
        res["source_rows"] = {t: conn.execute(f"SELECT count(*) FROM shop.{t}").fetchone()[0]
                              for t in ("customers", "products", "orders", "payments", "reviews")}
        spec = Spec.load(SPEC)
        apply_spec(conn, spec, indexes=indexes)
        g = spec.graph
        t1 = datetime.now(UTC).replace(microsecond=0)
        res["load_first_s"], st = timed(lambda: loader.load(conn, conn, spec, t1))
        res["created"] = sum(st.created.values())
        res["graph_mb"] = round(float(conn.execute(
            "SELECT sum(pg_total_relation_size(c.oid)) FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace "
            "WHERE s.nspname = %s AND c.relkind = 'r'", (g,)).fetchone()[0]) / 2**20, 1)
        res["load_same_s"], st = timed(lambda: loader.load(conn, conn, spec, t1 + timedelta(hours=1)))
        res["unchanged"] = sum(st.unchanged.values())
        conn.execute(CHANGE)
        t3 = t1 + timedelta(hours=2)
        res["load_changed_s"], st = timed(lambda: loader.load(conn, conn, spec, t3))
        res["changed_created"], res["changed_closed"] = sum(st.created.values()), sum(st.closed.values())
        res["queries_ms"] = {}
        for label, (q, cols) in QUERIES.items():
            res["queries_ms"][label] = {
                "owner": median_ms(conn, g, q, cols),
                "sales_north": median_ms(conn, g, q, cols, "sales_north"),
                "sales_north_as_of_first": median_ms(conn, g, q, cols, "sales_north", t1.isoformat()),
            }
        res["prune_s"], deleted = timed(lambda: prune(conn, g, t3 + timedelta(seconds=1), apply=True))
        res["pruned"] = sum(deleted.values()) if isinstance(deleted, dict) else deleted
    return res


def main() -> None:
    admin, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    args = sys.argv[3:]
    indexes = "--indexes" in args
    for n in (int(a) for a in args if a != "--indexes"):
        r = one(admin, n, indexes)
        (out / f"scale_{n}{'_indexes' if indexes else ''}.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
        print(json.dumps(r))


if __name__ == "__main__":
    main()
