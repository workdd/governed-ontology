"""A made-up market over one year, for the public demo: 12 monthly loads of a graph worth looking at.

    python demos/market/demo.py DSN market-scenarios.json
    governed-ontology dashboard --dsn DSN --graph marketgraph --scenarios market-scenarios.json

Needs a superuser DSN on a fresh database with Apache AGE. Every name and number comes from a seeded generator, so each
run writes the same rows. What happens, besides customers, orders and reviews arriving every month:

    2026-04-01  Nora moves from the north to the south
    2026-06-01  version 2 of the ontology is approved and adds Suppliers
    2026-09-01  order 1012 is cancelled: it and its payment are deleted
    2026-10-01  a product gets a new price

tour.json holds the views the public demo's tour walks through; the texts are in the app's strings.js.
"""

from __future__ import annotations

import json
import random
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from governed_ontology import db, governance, instants, loader
from governed_ontology.cli import apply_spec
from governed_ontology.spec import Spec

HERE = Path(__file__).resolve().parent
NAMES = ("Nora Omar Pia Quin Rosa Sven Tess Uma Viggo Wren Xander Yara Zeno Alma Bruno Clio Dario Edda Faye Gil Hedda Ines "
         "Jonas Kira Lars Mila Nils Oona Pavel Runa Silas Thea Ugo Vera Wim Ylva").split()
PRODUCTS = [("Kettle", "kitchen", 39.9), ("Teapot", "kitchen", 24.5), ("Mug", "kitchen", 9), ("Tray", "kitchen", 14),
            ("Desk lamp", "home", 32), ("Blanket", "home", 45), ("Vase", "home", 19), ("Clock", "home", 28),
            ("Notebook", "paper", 6), ("Pen set", "paper", 12), ("Calendar", "paper", 11), ("Backpack", "travel", 64),
            ("Bottle", "travel", 18), ("Umbrella", "travel", 22)]
SUPPLIERS = [("Clayworks", "PT"), ("Northlight", "SE"), ("Paper Lane", "NL"), ("Farwell Goods", "DE"), ("Loom & Co", "IE")]
SUPPLIER_OF = {"kitchen": 1, "home": 2, "paper": 3, "travel": 4}
ROLES = {"sales_north": ("sales", "region_north"), "sales_south": ("sales", "region_south"),
         "sales_all": ("sales", "region_north", "region_south"), "finance_all": ("finance", "region_north", "region_south"),
         "support_north": ("support", "region_north"), "reviewer": ("ontology_owner",)}
SCHEMA = """
CREATE SCHEMA market;
CREATE TABLE market.customers (id int PRIMARY KEY, name text NOT NULL, region text NOT NULL, tier text NOT NULL);
CREATE TABLE market.suppliers (id int PRIMARY KEY, name text NOT NULL, country text NOT NULL);
CREATE TABLE market.products (id int PRIMARY KEY, name text NOT NULL, category text NOT NULL, price numeric(8,2) NOT NULL,
                              supplier_id int NOT NULL REFERENCES market.suppliers(id));
CREATE TABLE market.orders (id int PRIMARY KEY, customer_id int NOT NULL REFERENCES market.customers(id),
                            product_id int NOT NULL REFERENCES market.products(id), quantity int NOT NULL,
                            status text NOT NULL, placed_on date NOT NULL);
CREATE TABLE market.payments (id int PRIMARY KEY, order_id int NOT NULL REFERENCES market.orders(id), method text NOT NULL,
                              amount numeric(8,2) NOT NULL);
CREATE TABLE market.reviews (id int PRIMARY KEY, product_id int NOT NULL REFERENCES market.products(id), title text NOT NULL,
                             stars int NOT NULL);
"""


class Market:
    """The source database, changing month by month."""

    def __init__(self, conn):
        self.conn, self.rng = conn, random.Random(20260101)
        self.customers = self.orders = self.reviews = 0

    def add_customers(self, n: int) -> None:
        for _ in range(n):
            self.customers += 1
            region = "north" if self.customers in (1, 3) else self.rng.choice(("north", "south"))
            self.conn.execute("INSERT INTO market.customers VALUES (%s, %s, %s, %s)", (
                self.customers, NAMES[self.customers - 1], region, self.rng.choice(("basic", "basic", "plus", "gold"))))

    def add_orders(self, n: int, month: int, customer: int | None = None) -> None:
        for _ in range(n):
            self.orders += 1
            oid, product = 1000 + self.orders, self.rng.randint(1, len(PRODUCTS))
            buyer = customer or min(self.rng.randint(1, self.customers), self.rng.randint(1, self.customers))
            count = self.rng.choice((1, 1, 1, 2, 3))
            placed = date(*((2025, 12) if month == 1 else (2026, month - 1)), self.rng.randint(1, 28))
            self.conn.execute("INSERT INTO market.orders VALUES (%s, %s, %s, %s, 'open', %s)",
                              (oid, buyer, product, count, placed))
            if self.rng.random() < 0.75:
                self.conn.execute("INSERT INTO market.payments VALUES (%s, %s, %s, %s)", (
                    5000 + self.orders, oid, self.rng.choice(("card", "card", "transfer")),
                    round(PRODUCTS[product - 1][2] * count, 2)))

    def add_reviews(self, n: int) -> None:
        for _ in range(n):
            self.reviews += 1
            stars = self.rng.choice((2, 3, 4, 4, 5, 5))
            self.conn.execute("INSERT INTO market.reviews VALUES (%s, %s, %s, %s)", (
                self.reviews, self.rng.randint(1, len(PRODUCTS)), f"{stars} stars", stars))

    def month(self, m: int) -> None:
        """What changed in the source before the load of month m."""
        if m == 1:
            for i, s in enumerate(SUPPLIERS, 1):
                self.conn.execute("INSERT INTO market.suppliers VALUES (%s, %s, %s)", (i, *s))
            for i, (name, category, price) in enumerate(PRODUCTS, 1):
                self.conn.execute("INSERT INTO market.products VALUES (%s, %s, %s, %s, %s)", (
                    i, name, category, price, 5 if name == "Blanket" else SUPPLIER_OF[category]))
            self.add_customers(12)
            self.add_orders(3, m, customer=1)
            self.add_orders(17, m)
            self.add_reviews(6)
            return
        self.add_customers(2)
        self.add_orders(6, m)
        self.add_reviews(2)
        shipped = self.rng.sample(range(1001, 1000 + self.orders - 5), 2)
        self.conn.execute("UPDATE market.orders SET status = 'shipped' WHERE id = ANY(%s)", (shipped,))
        if m == 4:
            self.conn.execute("UPDATE market.customers SET region = 'south' WHERE name = 'Nora'")
        if m == 9:
            self.conn.execute("DELETE FROM market.payments WHERE order_id = 1012")
            self.conn.execute("DELETE FROM market.orders WHERE id = 1012")
        if m == 10:
            self.conn.execute("UPDATE market.products SET price = 34.90 WHERE name = 'Kettle'")


def version(n: int) -> Spec:
    raw = yaml.safe_load((HERE / "ontology.yaml").read_text(encoding="utf-8"))
    raw["version"] = n
    if n == 1:
        for label in ("Suppliers", "SUPPLIED_BY"):
            del raw["labels"][label]
    return Spec.from_dict(raw)


def certify(conn, spec: Spec) -> None:
    """Propose as the login, approve as someone else, apply."""
    governance.propose(conn, spec)
    with conn.transaction():
        conn.execute("SET LOCAL ROLE reviewer")
        governance.approve(conn, spec.graph, spec.version, "reviewed for the demo")
    apply_spec(conn, spec, indexes=True)
    governance.record_apply(conn, spec)


def scenarios(before_nora: str) -> list[dict]:
    each = [{"label": r, "role": r} for r in ("sales_all", "sales_north", "sales_south", "support_north")]
    people = "MATCH (c:Customers) RETURN c.region, count(*) ORDER BY c.region"
    nora = "MATCH (o:Orders)-[:ORDERED_BY]->(c:Customers {name: 'Nora'}) RETURN c.name, c.region, count(o)"
    order = "MATCH (o:Orders {id: 1012}) RETURN o.id, o.status"
    sold = "MATCH (o:Orders) RETURN count(o), sum(o.quantity)"
    return [
        {"title": "How many orders are there?", "columns": ["orders", "units"], "cypher": sold, "runs": each,
         "description": "Four roles ask the same question and each gets the answer for its own part of the graph. An order "
                        "follows its customer's region. support_north has no grant on Orders and is refused."},
        {"title": "Who are the customers?", "columns": ["region", "customers"], "cypher": people, "runs": each,
         "description": "Customers carry a row rule on region. Support may read customers, but only those of its region."},
        {"title": "A customer moves", "columns": ["customer", "region", "orders"], "cypher": nora,
         "description": "Nora moved from the north to the south before the April load. Reading the past needs the access of "
                        "then and of now, so of March neither team sees Nora; sales_all, in both regions, does.",
         "runs": [{"label": "sales_all, March", "role": "sales_all", "as_of": "2026-03-15"},
                  {"label": "sales_north, March", "role": "sales_north", "as_of": "2026-03-15"},
                  {"label": "sales_south, March", "role": "sales_south", "as_of": "2026-03-15"},
                  {"label": "sales_south, now", "role": "sales_south"}]},
        {"title": "A deleted order stays in the past", "columns": ["order", "status"], "cypher": order,
         "description": "Order 1012 was deleted from the source before the September load. The load closes its version instead "
                        "of erasing it.",
         "runs": [{"label": "August", "role": "sales_all", "as_of": "2026-08-15"},
                  {"label": "September", "role": "sales_all", "as_of": "2026-09-15"}]},
        {"title": "What did the report know?", "columns": ["orders", "units"], "cypher": sold,
         "description": "The same question as the graph stood before the April load, and now. known_at gives back the answer a "
                        "report run at that moment showed.",
         "runs": [{"label": "before the April load", "role": "sales_all", "known_at": before_nora},
                  {"label": "now", "role": "sales_all"}]},
    ]


def build(dsn: str) -> list[dict]:
    with db.connect(dsn) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS age")
        conn.execute(SCHEMA)
        for name in ("sales", "finance", "support", "region_north", "region_south", "ontology_owner"):
            conn.execute(f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{name}') "
                         f"THEN CREATE ROLE {name}; END IF; END $$")
        for name, groups in ROLES.items():
            conn.execute(f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{name}') "
                         f"THEN CREATE ROLE {name} IN ROLE {', '.join(groups)}; END IF; END $$")
        governance.install(conn)
        spec, market, before_nora = version(1), Market(conn), ""
        certify(conn, spec)
        for m in range(1, 13):
            market.month(m)
            if m == 4:
                before_nora = conn.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
            if m == 6:
                spec = version(2)
                certify(conn, spec)
            loader.load(conn, conn, spec, datetime(2026, m, 1, tzinfo=UTC))
        for name, m, note in (("spring-review", 3, "before Nora moved"), ("half-year", 7, "the half-year report used this")):
            instants.add_tag(conn, "marketgraph", name, datetime(2026, m, 1, tzinfo=UTC), note)
    return scenarios(before_nora)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    out = build(sys.argv[1])
    Path(sys.argv[2]).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"market built; scenarios written to {sys.argv[2]}")
