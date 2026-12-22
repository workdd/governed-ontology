"""The dashboard in a real browser: what it draws is what the database answers the same role at the same instant.

Needs Playwright and a Chromium: `uv run playwright install chromium`, or GOVERNED_ONTOLOGY_BROWSER_WS with the address
of a `playwright run-server` of the same version. Without either the tests are skipped, except in CI, where they fail.
"""

import json
import os
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_mcp import served as age_served  # noqa: F401  (fixture)
from test_postgres_store import served as plain_served  # noqa: F401  (fixture)

from governed_ontology import backend, db, governance, loader
from governed_ontology.dashboard import export, serve
from governed_ontology.sqltext import qi

pytestmark = pytest.mark.integration
playwright = pytest.importorskip("playwright.sync_api")
T1, T2 = "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"


@pytest.fixture(scope="module")  # not the session: while Playwright runs, asyncio.run() in other tests fails
def chromium():
    with playwright.sync_playwright() as p:
        try:
            ws = os.environ.get("GOVERNED_ONTOLOGY_BROWSER_WS")
            browser = p.chromium.connect(ws) if ws else p.chromium.launch()
        except playwright.Error as e:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"no browser: {str(e).splitlines()[0]}")
        yield browser
        browser.close()


@pytest.fixture(params=["age", "postgres"])
def store(request):
    """DSNs of the shop's graph in each store that keeps it in tables."""
    return request.getfixturevalue("age_served" if request.param == "age" else "plain_served")


@contextmanager
def running(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def opened(chromium, url):
    """A page that fails the test when the browser reports any error, or asks another host for anything."""
    page, problems = chromium.new_page(viewport={"width": 1280, "height": 860}), []
    page.set_default_timeout(15_000)
    page.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    own = ("/".join(url.split("/")[:3]) + "/", "data:", "blob:")
    page.on("request", lambda r: None if r.url.startswith(own) else problems.append(r.url))
    try:
        page.goto(url)
        settled(page)
        yield page
        assert problems == []
    finally:
        page.close()


def settled(page):
    page.wait_for_selector("body[data-ready]")
    for _ in range(100):
        before = page.get_attribute("body", "data-ready")
        page.wait_for_timeout(120)
        asked = page.get_attribute("body", "data-asked") or before  # the sign-in and start pages ask for nothing
        if page.get_attribute("body", "data-ready") == before == asked and not page.query_selector(".busy, .loading"):
            return
    raise AssertionError("the page did not settle")


def drawn(page, only="node"):
    """Ids on the canvas, without the ones a comparison added as removed."""
    return set(page.evaluate("(s) => window.explore.cy.elements(s).map((n) => n.id())", only))


def visible(dsn, role, as_of=None):
    """label|key of every vertex the role may read at the instant, asked of the tables directly."""
    with db.connect(dsn) as conn:
        b = backend.for_connection(conn, "shopgraph")
        with conn.transaction(), db.as_role(conn, role, as_of):
            out = set()
            for label in ("Customers", "Orders", "Products", "Payments", "Reviews"):
                table = f'shopgraph.{qi(label)}'
                if conn.execute("SELECT has_table_privilege(%s, 'SELECT')", (table,)).fetchone()[0]:
                    out |= {f"{label}|{k}" for k, in conn.execute(f"SELECT {b.dialect.prop('_key', 'properties')} FROM {table}")}
            return out


def test_the_graph_follows_the_role_and_the_timeline(chromium, store):
    with running(serve(store["admin"], "shopgraph", port=0)) as url, opened(chromium, url) as page:
        role = page.input_value("#role")
        assert role and drawn(page) == visible(store["admin"], role)  # an all-seeing login starts as a role
        assert not [w for w in ("null", "undefined") if w in page.inner_text("body").split()]
        for role in ("sales_north", "support", "finance"):
            page.select_option("#role", role)
            settled(page)
            assert drawn(page) == visible(store["admin"], role), role
            assert role in page.inner_text("#canvas h1")
        page.select_option("#role", "sales_north")
        settled(page)
        page.focus("[data-end=at]")
        page.keyboard.press("Home")
        settled(page)
        assert drawn(page) == visible(store["admin"], "sales_north", T1)
        names = page.evaluate("() => window.explore.cy.nodes().map((n) => n.data('text'))")
        assert "Ada" in names and "Ada L." not in names
        page.reload()  # the address holds the view
        settled(page)
        assert page.input_value("#role") == "sales_north" and "2026-01-01" in page.inner_text("#canvas h1")
        page.keyboard.press("Tab")
        page.select_option("#role", "")  # the login itself, which bypasses row-level security: one version per row
        settled(page)
        with db.connect(store["admin"]) as conn:
            rows = sum(conn.execute(f"SELECT count(*) FROM shop.{t}").fetchone()[0]
                       for t in ("customers", "orders", "products", "payments", "reviews"))
        assert len(drawn(page)) == rows
        assert "bypasses row-level security" in page.inner_text("#side")


def test_comparing_two_instants_marks_what_changed(chromium, store):
    with db.connect(store["admin"]) as conn:
        conn.execute("DELETE FROM shop.reviews WHERE id = (SELECT min(id) FROM shop.reviews)")
        conn.execute("INSERT INTO shop.products SELECT max(id) + 1, 'Lamp', 12 FROM shop.products")
        loader.load(conn, conn, governance.applied_spec(conn, "shopgraph"), datetime(2026, 3, 1, tzinfo=UTC))
    with running(serve(store["admin"], "shopgraph", port=0)) as url, opened(chromium, url + "#explore?role=sales_north") as page:
        page.click("#compare-toggle")
        settled(page)
        marks = {k: page.evaluate("(s) => window.explore.cy.nodes(s).map((n) => n.data('text'))", f".{k}")
                 for k in ("added", "removed", "changed")}
        assert marks["added"] == ["Lamp"] and len(marks["removed"]) == 1 and marks["changed"] == []
        assert drawn(page) - drawn(page, ".removed") == visible(store["admin"], "sales_north")
        page.focus("[data-end=from]")
        page.keyboard.press("Home")
        settled(page)
        assert page.evaluate("() => window.explore.cy.nodes('.changed').map((n) => n.data('text'))") == ["Ada L."]
        assert "1 added" in page.inner_text("#diff") and "1 changed" in page.inner_text("#diff")
        page.click("#nav a[data-view=changes]")
        settled(page)
        text = page.inner_text("#changes")
        assert "Lamp" in text and "Ada L." in text


def test_a_node_says_why_the_role_sees_it_and_shows_its_history(chromium, store):
    with running(serve(store["admin"], "shopgraph", port=0)) as url, opened(chromium, url + "#explore?role=sales_north") as page:
        page.fill("#find", "ada")
        page.click("#found button")
        settled(page)
        text = page.inner_text("#side")
        assert "sales_north is in sales, which reads Customers" in text and "region = north" in text and "region_north" in text
        assert "2026-02-01" in text and "Ada L." in text and "changed" in text
        page.click("#expand")
        settled(page)
        assert "ORDERS_CUSTOMER" in page.inner_text("#side")
        page.click("[data-mode=model]")
        settled(page)
        page.click("#side button.line >> nth=0")
        settled(page)
        assert "Who may read it" in page.inner_text("#side")


def test_every_screen_and_every_old_link_opens(chromium, store):
    with running(serve(store["admin"], "shopgraph", port=0)) as url:
        with opened(chromium, url) as page:
            for view, title in (("compare", "Compare roles"), ("changes", "Changes"), ("access", "Access"),
                                ("versions", "Versions"), ("loads", "Loads"), ("query", "Query")):
                page.click(f"#nav a[data-view={view}]")
                settled(page)
                assert page.inner_text("#main h1") == title and not page.query_selector(".err"), view
            page.click("#run-query")  # Cypher on AGE, SQL on plain PostgreSQL
            settled(page)
            assert "Customers" in page.inner_text("#result")
            page.click("#nav a[data-view=access]")
            settled(page)
            page.click("#audit")
            settled(page)
            assert "matches" in page.inner_text(".matrix") and "sees rows it should not" not in page.inner_text(".matrix")
        for old, title in (("#scenarios", "Compare roles"), ("?scenario=1#scenarios", "Compare roles"), ("#time", "Changes"),
                           ("#overview", "What "), ("#loads", "Loads")):
            with opened(chromium, url + old) as page:
                assert page.inner_text("#main h1").startswith(title), old
                if "=1" in old:
                    assert page.inner_text(".tabs button.on") == "Valid time (as_of)"


def test_text_from_the_data_is_never_run(chromium, store):
    evil = "<img src=x onerror=document.title='run'>"
    with db.connect(store["admin"]) as conn:
        conn.execute("UPDATE shop.customers SET name = %s WHERE id = 1", (evil,))
        loader.load(conn, conn, governance.applied_spec(conn, "shopgraph"), datetime(2026, 3, 1, tzinfo=UTC))
    with running(serve(store["admin"], "shopgraph", port=0)) as url, opened(chromium, url + "#explore?role=sales_north") as page:
        page.fill("#find", "onerror")
        page.click("#found button")
        settled(page)
        assert evil in page.inner_text("#side") and not page.query_selector("#main img") and page.title() != "run"
        page.goto(url + "#changes?role=sales_north")
        settled(page)
        assert evil in page.inner_text("#changes") and not page.query_selector("#main img")


def test_a_static_copy_works_under_a_path_with_no_server(chromium, store, tmp_path):
    scenarios = tmp_path / "s.json"
    ask = {"sql": 'SELECT count(*) AS n FROM "Customers"'} if "olaf" not in store else {
        "cypher": "MATCH (c:Customers) RETURN count(c)", "columns": ["n"]}
    scenarios.write_text(json.dumps([{"title": "Who sees whom", "labels": ["Orders", "Customers"], **ask,
                                      "runs": [{"role": "sales_north"}, {"role": "support"}]}]), encoding="utf-8")
    export(store["admin"], "shopgraph", str(tmp_path / "site" / "demo"), str(scenarios))

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    host = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path / "site")))
    with running(host) as root, opened(chromium, root + "demo/") as page:
        assert page.input_value("#role") == "sales_north" and "Static copy" in page.inner_text("#top")
        assert drawn(page) == visible(store["admin"], "sales_north")
        page.focus("[data-end=at]")
        page.keyboard.press("Home")
        settled(page)
        assert drawn(page) == visible(store["admin"], "sales_north", T1)
        orders = sum(n.startswith("Orders|") for n in drawn(page))  # the counts beside the graph are of the same instant
        assert page.inner_text("#side .line.pick:has-text('Orders') >> nth=0").split()[-1] == str(orders)
        page.click("#compare-toggle")
        settled(page)
        page.fill("#find", "ada")
        page.click("#found button")
        settled(page)
        assert "changed" in page.inner_text("#side") and "region_north" in page.inner_text("#side")
        page.select_option("#role", "support")
        settled(page)
        assert drawn(page) - drawn(page, ".removed") == visible(store["admin"], "support", T2)
        for view in ("compare", "changes", "access", "versions", "loads", "query"):
            page.click(f"#nav a[data-view={view}]")
            settled(page)
            assert not page.query_selector(".err"), view
