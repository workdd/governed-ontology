"""The public demo's market: the same rows on every run, and the story its texts tell is what the database answers."""

import importlib.util
import json
from pathlib import Path

import psycopg
import pytest

from governed_ontology import db
from governed_ontology.dashboard import Data
from governed_ontology.explore import MAX_NODES

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("market_demo", ROOT / "demos" / "market" / "demo.py")
market = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(market)
pytestmark = pytest.mark.integration


@pytest.fixture
def data(database):
    with db.connect(database) as conn:
        before = {r for r, in conn.execute("SELECT rolname FROM pg_roles")}
    yield Data(database, "marketgraph", market.build(database))
    with db.connect(database) as conn:  # roles belong to the server, which other tests share
        for role in set(market.ROLES) - before:
            conn.execute(f"DROP ROLE {role}")


def test_the_source_is_the_same_on_every_run(plain_server):
    seen = []
    with psycopg.connect(plain_server, autocommit=True) as conn:
        for _ in range(2):
            conn.execute(market.SCHEMA)
            m = market.Market(conn)
            for month in range(1, 13):
                m.month(month)
            seen.append([conn.execute(f"SELECT * FROM market.{t} ORDER BY id").fetchall()
                         for t in ("customers", "suppliers", "products", "orders", "payments", "reviews")])
            conn.execute("DROP SCHEMA market CASCADE")
    assert seen[0] == seen[1]


def test_the_demo_tells_what_the_database_answers(data):
    # the demo draws each role's graph whole, so what is missing from it is what the role may not see
    counts = {}
    for role in ("sales_all", "sales_north", "sales_south", "support_north"):
        g = data.graph_at(role)["graph"]
        assert g["truncated"] == [] and len(g["vertices"]) <= MAX_NODES, role
        counts[role] = len([v for v in g["vertices"] if v["label"] == "Orders"])
    assert counts["sales_north"] + counts["sales_south"] == counts["sales_all"] and counts["support_north"] == 0
    answers = []
    for s in data.scenarios()["scenarios"]:
        answers.append([r.get("rows") for r in data.compare(s["cypher"], s["columns"], s["runs"], s.get("labels") or [])["runs"]])
    orders, _, nora, deleted, known = answers
    assert orders[0][0]["orders"] == orders[1][0]["orders"] + orders[2][0]["orders"] and not orders[3]
    assert [bool(rows) for rows in nora] == [True, False, False, True]  # of March neither team sees Nora
    assert [bool(rows) for rows in deleted] == [True, False]
    assert known[0][0]["orders"] < known[1][0]["orders"]


def test_every_step_of_the_tour_shows_what_its_text_says(data):
    tour = json.loads((ROOT / "demos" / "market" / "tour.json").read_text(encoding="utf-8"))
    texts = (ROOT / "src" / "governed_ontology" / "web" / "app" / "strings.js").read_text(encoding="utf-8")
    assert all(f"title_{i}:" in texts and f"text_{i}:" in texts for i in range(1, len(tour) + 1))
    assert f"title_{len(tour) + 1}:" not in texts
    past, node = tour[2], tour[3]
    changed = data.changes(past["from"], past["at"], past["role"])["changes"]
    assert [c["change"] for c in changed if c["label"] == "Customers" and c["key"] == "[1]"] == ["added"]
    label, key = node["node"].split("|")
    assert data.node(label, key, node["role"])["vertex"]["text"] == "Nora"
    with db.connect(data.dsn) as conn:
        region, = conn.execute("SELECT region FROM market.customers WHERE id = 1").fetchone()
    assert region == "south"
