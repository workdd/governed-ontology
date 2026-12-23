"""Access and Loads as pictures: what they show is what the database answers the same role, asked in plain SQL."""

import base64
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations

import psycopg
import pytest
from test_app import chromium, opened, running, settled, store  # noqa: F401  (fixtures)
from test_mcp import served as age_served  # noqa: F401  (fixture of store)
from test_postgres_store import served as plain_served  # noqa: F401  (fixture of store)

from governed_ontology import backend, db, governance, loader, prune, runs
from governed_ontology.access_map import _values
from governed_ontology.dashboard import DashboardError, Data, export, serve
from governed_ontology.sqltext import qi

pytestmark = pytest.mark.integration
T1, T2, T3 = (f"2026-0{m}-01T00:00:00+00:00" for m in (1, 2, 3))
LABELS = ("Customers", "Orders", "Products", "Payments", "Reviews")


def test_the_values_of_a_row_rule_come_from_the_roles_held():
    held = {"sales", "region_north", "region_south", "my_region_x"}
    assert _values("region_{value}", held) == ["north", "south"]
    assert _values("{value}_desk", {"a.desk", "north_desk"}) == ["north"]
    assert _values("team_{value}_{value}", {"team_north_west_north_west", "team_a_b"}) == ["north_west"]
    assert _values("region_{value}", {"region_"}) == [""]  # an empty value is a value
    assert _values("everyone", held) == [] and _values(None, held) == []


def reach(a, role):
    """Labels a role gets to along the memberships and grants drawn."""
    up = {r["role"]: r["in"] for r in a["roles"]}
    held, todo = set(), [role]
    while todo:
        r = todo.pop()
        held.add(r)
        todo += up[r]
    return {g["label"] for g in a["grants"] if g["role"] in held}


def readable(dsn, role):
    """Labels PostgreSQL lets the role read, asked of its own catalog."""
    with db.connect(dsn) as conn:
        return {n for n, in conn.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                                         "WHERE n.nspname = 'shopgraph' AND c.relkind = 'r' AND c.relname !~ '^_' "
                                         "AND has_table_privilege(%s, c.oid, 'SELECT')", (role,))}


def rows(dsn, role, label, at):
    """key -> properties of a label's rows as the role reads them at an instant; None when it is refused."""
    with db.connect(dsn) as conn:
        b = backend.for_connection(conn, "shopgraph")
        try:
            with conn.transaction(), db.as_role(conn, role, at):
                got = conn.execute(f"SELECT {b.dialect.prop('_key', 'properties')}, properties::text FROM shopgraph.{qi(label)}")
                return {k: {n: v for n, v in db.loads(p).items() if not n.startswith("_")} for k, p in got}
        except psycopg.errors.InsufficientPrivilege:
            return None


def third_load(dsn):
    """Brook's order goes, a product comes, Cyd moves to the south, and finance's payments grow by one."""
    with db.connect(dsn) as conn:
        conn.execute("DELETE FROM shop.reviews WHERE id = (SELECT min(id) FROM shop.reviews)")
        conn.execute("INSERT INTO shop.products SELECT max(id) + 1, 'Lamp', 12 FROM shop.products")
        conn.execute("UPDATE shop.payments SET card_last4 = '0000' WHERE id = (SELECT min(id) FROM shop.payments)")
        conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")
        loader.load(conn, conn, governance.applied_spec(conn, "shopgraph"), datetime(2026, 3, 1, tzinfo=UTC))


# ---------------------------------------------------------------- access
def test_the_lines_lead_where_the_database_lets_the_role_go(store):  # noqa: F811
    a = Data(store["admin"], "shopgraph").access("sales_north")
    assert a["spec_known"] and a["role"] == "sales_north" and a["left_out"] == 0
    for r in a["roles"]:
        assert reach(a, r["role"]) == readable(store["admin"], r["role"]), r["role"]
    north = next(r for r in a["roles"] if r["role"] == "sales_north")
    assert north["in"] == ["sales"] and north["values"]["Customers"] == ["north"]
    assert not [g for g in a["grants"] if g["role"] == "sales_north"]  # it reads through sales, and holds no grant itself
    rule = next(l["rule"] for l in a["labels"] if l["label"] == "Customers")
    assert rule == {"from_edge": None, "column": "region", "role": "region_{value}", "if_missing": "deny"}


def test_a_reader_whose_select_was_taken_away_has_no_line(store):  # noqa: F811
    with db.connect(store["admin"]) as conn:  # the applied version still names finance
        conn.execute('REVOKE SELECT ON shopgraph."Payments" FROM finance')
    a = Data(store["admin"], "shopgraph").access("finance")
    assert "Payments" not in reach(a, "finance") and reach(a, "finance") == readable(store["admin"], "finance")


def test_a_person_of_a_team_does_not_ask_the_past_of_others(store):  # noqa: F811
    """An approver who also reads may read the spec, and the shared login may act as everyone; the person may not."""
    with db.connect(store["admin"]) as conn:
        conn.execute("DROP ROLE IF EXISTS lead_reviewer")
        conn.execute("CREATE ROLE lead_reviewer IN ROLE reviewer, sales")
    shared = Data(store["admin"], "shopgraph")
    person = Data(store["admin"], "shopgraph", person="lead_reviewer")
    for d, unknown in ((shared, False), (person, True)):
        a = d.access(None, T1)
        assert a["spec_known"]
        support = next(r for r in a["roles"] if r["role"] == "support")
        assert support["unknown_then"] is unknown and bool(reach(a, "support")) is not unknown


def test_rows_the_audit_cannot_judge_are_counted_apart(store, monkeypatch):  # noqa: F811
    from governed_ontology.audit import ProbeResult
    d = Data(store["admin"], "shopgraph")
    assert d.matrix(["sales_north"], None, True)["unchecked"] == {}
    real = backend.for_connection

    def unsure(conn, graph):
        b = real(conn, graph)
        monkeypatch.setattr(type(b), "audit", lambda self, spec, roles, at=None: [
            ProbeResult("sales_north", "label:Customers", unverifiable=2)])
        return b
    monkeypatch.setattr(backend, "for_connection", unsure)
    m = d.matrix(["sales_north"], None, True)
    assert m["unchecked"] == {"sales_north": {"label:Customers": 2}} and m["audit"]["sales_north"]["label:Customers"] == "ok"


def test_counts_over_pruned_versions_say_so(store):  # noqa: F811
    d = Data(store["admin"], "shopgraph")
    assert not any(l["pruned"] or l["incomplete"] for l in d.load_changes("sales_north")["loads"])
    with db.connect(store["admin"]) as conn:
        prune.prune(conn, "shopgraph", datetime(2026, 2, 1, tzinfo=UTC), apply=True,
                    dialect=backend.for_connection(conn, "shopgraph").dialect)
    assert d.load_changes("sales_north")["loads"][-1]["pruned"]


def test_a_login_no_rule_applies_to_is_not_drawn_as_a_reader(store):  # noqa: F811
    a = Data(store["admin"], "shopgraph").access()
    assert a["role"] is None and "postgres" not in {r["role"] for r in a["roles"]}


def test_a_reader_gets_its_own_lines_and_learns_nothing_of_the_others(store):  # noqa: F811
    login = store["nina"]
    a = Data(login, "shopgraph").access()
    assert a["role"] == "nina" and not a["spec_known"]
    assert reach(a, "nina") == readable(store["admin"], "nina")
    assert "Payments" not in json.dumps(a) and "finance" not in json.dumps(a)


def test_a_past_instant_needs_the_access_of_then_and_of_now(store):  # noqa: F811
    """support becomes a reader of Orders after the second load, and loses Reviews."""
    from governed_ontology.cli import apply_spec
    with db.connect(store["admin"]) as conn:
        spec = governance.applied_spec(conn, "shopgraph")
        spec.version += 1
        spec.labels["Orders"].readers = sorted({*spec.labels["Orders"].readers, "support"})
        spec.labels["Reviews"].readers = [r for r in spec.labels["Reviews"].readers if r != "support"]
        governance.propose(conn, spec)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE reviewer")
            governance.approve(conn, "shopgraph", spec.version)
        apply_spec(conn, spec)
        governance.record_apply(conn, spec)
        loader.load(conn, conn, spec, datetime(2026, 3, 1, tzinfo=UTC))
    d = Data(store["admin"], "shopgraph")
    now, then = reach(d.access("support"), "support"), reach(d.access("support", T1), "support")
    assert "Orders" in now and "Orders" not in then  # granted since
    assert "Reviews" not in now and "Reviews" not in then  # taken away since
    assert "Customers" in now and "Customers" in then
    assert not rows(store["admin"], "support", "Orders", T1) and rows(store["admin"], "support", "Orders", None)
    # and no load before it says how many orders it changed
    for l in d.load_changes("support")["loads"]:
        if l["as_of"] < T3:
            assert "Orders" not in l["labels"] and "Orders" in l["not_compared"], l["as_of"]


# ----------------------------------------------------------------- loads
def expected(dsn, role, before, at):
    out = {}
    for label in LABELS:
        new = rows(dsn, role, label, at)
        if new is None:
            continue
        old = rows(dsn, role, label, before) if before else {}
        c = {"added": len(new.keys() - old.keys()), "removed": len(old.keys() - new.keys()),
             "changed": sum(old[k] != new[k] for k in old.keys() & new.keys())}
        if any(c.values()):
            out[label] = c
    return out


def nodes(load):
    return {n: {k: c[k] for k in ("added", "removed", "changed")} for n, c in load["labels"].items() if c["kind"] == "vertex"}


def test_each_load_counts_what_the_role_itself_reads_before_and_after(store):  # noqa: F811
    third_load(store["admin"])
    d = Data(store["admin"], "shopgraph")
    for role in ("sales_north", "support", "finance"):
        answer = d.load_changes(role)
        assert [(l["as_of"], l["before"]) for l in answer["loads"]] == [(T3, T2), (T2, T1), (T1, None)]
        assert not answer["partial"]
        for l in answer["loads"]:
            assert nodes(l) == expected(store["admin"], role, l["before"], l["as_of"]), (role, l["as_of"])
        assert {l["label"] for l in answer["labels"]} == readable(store["admin"], role)
    assert nodes(d.load_changes("finance")["loads"][0])["Payments"] == {"added": 0, "removed": 0, "changed": 1}


def test_a_label_the_role_cannot_read_leaves_no_trace_in_the_loads(store):  # noqa: F811
    third_load(store["admin"])
    for d, role in ((Data(store["admin"], "shopgraph"), "sales_north"), (Data(store["nina"], "shopgraph"), None)):
        answer = json.dumps(d.load_changes(role))
        assert "Payments" not in answer and "PAYMENTS" not in answer.upper().replace('"PARTIAL"', "")
    # an approver reads no row, so it learns of no load's size
    assert Data(store["admin"], "shopgraph").load_changes("reviewer")["loads"] == []


def test_the_login_that_sees_everything_counts_each_row_once(store):  # noqa: F811
    first = Data(store["admin"], "shopgraph").load_changes()["loads"][-1]
    assert nodes(first)["Customers"] == {"added": 3, "removed": 0, "changed": 0}  # Ada has two versions in the table
    bars = Data(store["admin"], "shopgraph").activity()["loads"][-1]
    assert bars["added"] == sum(c["added"] for c in nodes(first).values())


def test_a_role_that_cannot_be_viewed_is_refused(store):  # noqa: F811
    with pytest.raises((DashboardError, psycopg.Error), match="finance"):
        Data(store["nina"], "shopgraph").load_changes("finance")
    with pytest.raises(DashboardError, match="identifier"):
        Data(store["admin"], "shopgraph").access("x; DROP")


# --------------------------------------------------------- in the browser
@contextmanager
def app(chromium, store, view):  # noqa: F811
    with running(serve(store["admin"], "shopgraph", port=0)) as url, opened(chromium, url + view) as page:
        yield page


def test_access_is_drawn_and_a_line_shows_its_rows_and_its_check(chromium, store):  # noqa: F811
    with app(chromium, store, "#access?role=sales_north") as page:
        has = lambda css: set(page.evaluate("(s) => accessMap.elements(s).map((e) => e.id())", css))  # noqa: E731
        assert has("node.focus") == {"role:sales_north"} and has("node.locked") == {"label:Payments"}
        assert has("edge.path.member") == {"in:sales_north|sales"}
        assert has("edge.path.grant") == {f"may:sales|{l}" for l in LABELS if l != "Payments"}
        assert "role:finance" in has("node.dim") and "may:finance|Payments" in has("edge.dim")
        assert "may:sales|Customers" in has("edge.rule") and "may:sales|Products" not in has("edge.rule")
        assert page.evaluate("() => accessMap.getElementById('may:sales|Customers').data('text')") == "region = north"
        side = page.inner_text("#access-side")
        assert "Payments" in side and side.count("no grant") >= 1
        page.evaluate("() => accessMap.getElementById('may:sales|Customers').emit('tap')")
        page.wait_for_selector("#grant-check .tag")
        assert page.inner_text("#grant-rows") == str(len(rows(store["admin"], "sales_north", "Customers", None)))
        assert "Matches" in page.inner_text("#grant-check") and page.query_selector("#grant-check .tag.ok svg.icon")
        assert has("edge.ok") == {"may:sales|Customers"}
        page.evaluate("() => accessMap.getElementById('role:support').emit('tap')")  # another role: the whole app follows
        settled(page)
        assert page.input_value("#role") == "support" and has("node.focus") == {"role:support"}
        assert "label:Orders" in has("node.locked")
        page.click("[data-links=true]")
        assert len(has("node.label")) > len(LABELS)
        assert page.query_selector(".matrix") and page.query_selector("#audit")  # the tables stay below


def test_a_leak_and_an_over_block_are_said_in_words_and_with_an_icon(chromium, store):  # noqa: F811
    d = Data(store["admin"], "shopgraph")
    with db.connect(store["admin"]) as conn:  # a grant made by hand, and one taken away
        conn.execute('GRANT SELECT ON shopgraph."Payments" TO support')
        conn.execute('ALTER TABLE shopgraph."Payments" DISABLE ROW LEVEL SECURITY')
    try:
        assert d.matrix(["support"], with_audit=True)["audit"]["support"]["label:Payments"].startswith("leak")
        with app(chromium, store, "#access?role=support") as page:
            assert page.evaluate("() => accessMap.edges('.stray').map((e) => e.id())") == ["may:support|Payments"]
            page.click("#access-side [data-label=Payments]")
            page.wait_for_selector("#grant-check .tag")
            assert "Leak" in page.inner_text("#grant-check") and page.query_selector("#grant-check .tag.bad svg.icon")
            assert page.evaluate("() => accessMap.edges('.leak').length") == 1
    finally:
        with db.connect(store["admin"]) as conn:
            conn.execute('REVOKE SELECT ON shopgraph."Payments" FROM support')


def test_access_follows_the_timeline(chromium, store):  # noqa: F811
    third_load(store["admin"])
    with app(chromium, store, "#access?role=sales_north") as page:
        page.focus("[data-end=at]")
        page.keyboard.press("Home")
        settled(page)
        assert "2026-01-01" in page.inner_text("#access-side h2") and "then and of now" in page.inner_text("#access-side")
        shown = page.evaluate("() => accessMap.getElementById('label:Customers').data('text')")
        assert shown == f"Customers\n{len(rows(store['admin'], 'sales_north', 'Customers', T1))}"


def failed_run(dsn):
    with db.connect(dsn) as conn, pytest.raises(ValueError):
        with runs.record(conn, dsn, "shopgraph"):
            raise ValueError("orders is gone")


def test_loads_show_bars_failures_and_what_a_load_changed(chromium, store):  # noqa: F811
    failed_run(store["admin"])  # after the second load
    third_load(store["admin"])
    with app(chromium, store, "#loads?role=sales_north") as page:
        bars = {b["at"]: b for b in page.evaluate("""() => [...document.querySelectorAll('.per')].map((g) => ({
            at: g.dataset.load, on: g.classList.contains('on'),
            labels: Object.fromEntries([...g.querySelectorAll('[data-label]')].map((x) => [
              x.dataset.label, [...x.querySelectorAll('rect')].map((r) => r.getAttribute('class')).sort()])) }))""")}
        assert list(bars) == [T1, T2, T3] and bars[T3]["on"]
        for at, before in ((T3, T2), (T2, T1)):
            want = expected(store["admin"], "sales_north", before, at)
            drawn = {l: k for l, k in bars[at]["labels"].items() if l in LABELS}
            assert drawn == {l: sorted(k for k, n in c.items() if n) for l, c in want.items()}
        assert "Payments" not in page.text_content("#load-bars")
        assert "nothing is counted" in page.inner_text("#locked-labels") and "Payments" in page.inner_text("#locked-labels")
        order = page.evaluate("() => [...document.querySelectorAll('.per, .failure')].map((g) => g.dataset.load || 'failed')")
        assert order == [T1, T2, "failed", T3]

        page.click(f"[data-load='{T2}']")
        settled(page)
        assert "2026-02-01" in page.inner_text("#drawn-title")
        marks = lambda k: page.evaluate("(s) => loadMap.cy.nodes(s).map((n) => n.data('text'))", f".{k}")  # noqa: E731
        assert marks("changed") == ["Ada L."] and marks("added") == marks("removed") == []
        page.evaluate("() => loadMap.cy.nodes('.changed').emit('tap')")
        assert page.inner_text(".oldnew tbody tr").split() == ["name", "Ada", "→", "Ada", "L."]
        page.focus(f"[data-load='{T3}']")  # the keyboard does the same
        page.keyboard.press("Enter")
        settled(page)
        assert marks("added") == ["Lamp"] and len(marks("removed")) == 1

        page.click(".failure")
        page.wait_for_function("() => document.activeElement.id.startsWith('failure-')")
        assert "orders is gone" in page.evaluate("() => document.activeElement.innerText")


# ------------------------------------------------- changes stand out
def look(page, graph="loadMap"):
    """What each marked element of a drawing looks like on the screen."""
    return page.evaluate("""(name) => { const { cy } = window[name], zoom = cy.zoom();
        return cy.elements('.mark').map((e) => ({
        id: e.id(), node: e.isNode(), kind: ['added', 'changed', 'removed'].find((k) => e.hasClass(k)),
        said: e.data('said'), label: e.style('label'), level: e.numericStyle('z-index'), opacity: e.numericStyle('opacity'),
        color: e.style(e.isNode() ? 'border-color' : 'line-color'), line: e.style(e.isNode() ? 'border-style' : 'line-style'),
        size: e.isNode() ? e.renderedWidth() : e.numericStyle('width') * zoom,
        ring: e.isNode() ? e.numericStyle('border-width') * zoom : 0,
        sign: { '+': 'added', '~': 'changed', '−': 'removed' }[e.data('said')[0]] || null,
        ink: e.style('color'), weight: e.style('font-weight'),
        at: e.isNode() ? [e.renderedPosition('x') / cy.width(), e.renderedPosition('y') / cy.height()] : null })); }""", graph)


def boxes(page, graph):
    """The places of the names of the changes, in pixels."""
    return page.evaluate("""(name) => window[name].cy.nodes('.mark').filter((n) => n.style('label')).map((n) => {
        const z = window[name].cy.zoom();
        const b = n.boundingBox({ includeNodes: false, includeOverlays: false, includeUnderlays: false });
        return [n.id(), b.x1 * z, b.x2 * z, b.y1 * z, b.y2 * z]; })""", graph)


def test_a_change_stands_out_and_says_what_changed(chromium, store):  # noqa: F811
    """Ada is renamed, a lamp comes, a review goes. A card number changes too, for finance only."""
    third_load(store["admin"])
    with app(chromium, store, f"#explore?role=sales_north&from={T1.replace('+', '%2B')}") as page:
        seen = [m for m in look(page, "explore") if m["node"]]
        by = {k: [m for m in seen if m["kind"] == k] for k in ("added", "changed", "removed")}
        assert [m["said"] for m in by["changed"]] == ["~ Ada L.\nname: Ada → Ada L."] == [m["label"] for m in by["changed"]]
        assert [m["said"] for m in by["added"]] == ["+ Lamp"] and len(by["removed"]) == 1
        ada = by["changed"][0]
        for part in ("size", "ring", "color", "level", "opacity", "ink", "weight"):  # no kind stands out more than another
            assert len({round(m[part], 3) if isinstance(m[part], float) else m[part] for m in seen}) == 1, part
        assert ada["size"] > 25 and ada["ring"] > 3
        assert [{m["sign"] for m in by[k]} for k in by] == [{k} for k in by]  # + ~ − before the name say which it is
        assert {m["line"] for m in by["removed"]} == {"dashed"} and {m["line"] for m in by["changed"] + by["added"]} == {"solid"}
        labels = page.evaluate("() => [...new Set(explore.cy.nodes().map((n) => n.style('background-color')))]")
        assert len(labels) > 2 and ada["color"] not in labels
        chips = "() => [...document.querySelectorAll('#diff .chip')].map((b) => getComputedStyle(b).backgroundColor)"
        assert len(set(page.evaluate(chips))) == 1  # plain counts
        quiet = page.evaluate("() => explore.cy.nodes('.quiet').map((n) => n.numericStyle('opacity'))")
        assert max(quiet) < 0.5 < ada["opacity"]
        assert all(0 < x < 1 and 0 < y < 1 for m in seen for x, y in [m["at"]])  # the first view holds every change
        told = page.get_attribute("#cy", "aria-label")
        assert "Ada L., name: Ada → Ada L." in told
        words = told + " ".join(m["said"] + m["label"] for m in look(page, "explore")) + page.inner_text("body")
        assert "card_last4" not in words and "0000" not in words

        for _ in range(4):
            page.click("[aria-label='Zoom out']")
        page.wait_for_timeout(100)
        far = next(m for m in look(page, "explore") if m["kind"] == "changed")
        assert far["size"] == pytest.approx(ada["size"], rel=0.05)  # as large on the screen when zoomed out

        page.click("#diff [data-kind=changed]")
        now = {m["id"]: m for m in look(page, "explore") if m["node"]}
        assert page.get_attribute("#diff [data-kind=changed]", "aria-pressed") == "true"
        assert now.pop(ada["id"])["opacity"] == 1 and all(m["opacity"] < 0.2 and not m["label"] for m in now.values())
        page.keyboard.press("Enter")  # the chip keeps the focus, and lets go again
        assert all(m["opacity"] == 1 for m in look(page, "explore"))
        page.click("#diff [data-kind=changed]")
        page.evaluate("(id) => explore.cy.getElementById(id).emit('tap')", ada["id"])
        with page.expect_response("**/api/neighbours?*"):
            page.click("#expand")
        page.wait_for_timeout(300)
        assert page.get_attribute("#diff [data-kind=changed]", "aria-pressed") == "true"  # more links, still one kind
        assert page.evaluate("() => explore.only") == "changed"

        page.click("[data-mode=model]")
        settled(page)
        page.click("#nav a[data-view=changes]")
        page.click("#on-graph")  # the data, though the model was open last
        settled(page)
        assert any(m["kind"] == "changed" for m in look(page, "explore"))
        page.click("#compare-toggle")
        settled(page)
        assert look(page, "explore") == [] and not page.evaluate("() => explore.cy.nodes('.quiet').length")
        assert not page.is_visible("text=Fit changes")


def test_the_list_of_a_load_and_its_drawing_point_at_each_other(chromium, store):  # noqa: F811
    with app(chromium, store, f"#loads?role=sales_north&at={T2.replace('+', '%2B')}") as page:
        want = expected(store["admin"], "sales_north", T1, T2)["Customers"]["changed"]
        assert page.locator(f"[data-load='{T2}'] .count.changed").all_text_contents() == [f"~{want}"]
        row = page.locator("#load-side button.change")
        assert row.count() == 1 and "changed" in row.inner_text() and "name: Ada → Ada L." in row.inner_text()
        lit = lambda: page.evaluate("() => loadMap.cy.nodes('.lit.mark').map((n) => n.data('text'))")  # noqa: E731
        assert lit() == []
        page.focus("#load-side [data-kind=changed]")
        page.keyboard.press("Tab")  # on from the chip to the row
        assert lit() == ["Ada L."]
        page.keyboard.press("Shift+Tab")
        assert lit() == []
        page.evaluate("() => loadMap.cy.nodes('.changed').emit('mouseover')")
        assert "on" in row.get_attribute("class").split()
        page.evaluate("() => loadMap.cy.nodes('.changed').emit('mouseout')")
        assert "on" not in row.get_attribute("class").split()
        page.focus("#load-side button.change")
        page.keyboard.press("Enter")
        assert page.inner_text(".oldnew tbody tr").split() == ["name", "Ada", "→", "Ada", "L."]


def test_many_changes_and_changed_links_stay_readable(chromium, store):  # noqa: F811
    """Made-up answers, for what the shop does not have: links that carry values or lead elsewhere, and a crowd."""
    node = lambda label, i, text: {"label": label, "key": f"[{i}]", "text": text, "group": None, "properties": {"id": i}}
    vertices = [node("Orders", i, f"#{i}") for i in range(1, 121)] + [node("Products", i, f"Thing {i}") for i in range(1, 9)]
    link = lambda i, j: {"label": "ORDERS_PRODUCT", "from": ["Orders", f"[{i}]"], "to": ["Products", f"[{j}]"]}
    edges = [link(i, i % 8 + 1) for i in range(1, 121)]
    order = lambda i, change, **more: {"label": "Orders", "kind": "vertex", "key": f"[{i}]", "change": change, **more}
    fields = {"status": ["open", "shipped " * 9], "quantity": [1, 2], "note": [None, "x"]}
    crowd = [order(i, "changed", fields=fields) for i in range(1, 41)]
    crowd += [order(i, "added", properties={"id": i}) for i in range(41, 121)]
    few = [{**link(1, 2), "kind": "edge", "key": "a", "change": "changed", "fields": {},
            "was_from": ["Orders", "[1]"], "was_to": ["Products", "[5]"]},
           {**link(2, 3), "kind": "edge", "key": "b", "change": "changed", "fields": {"price": [3, 4], "rate": [1, 2]}},
           {**link(3, 4), "kind": "edge", "key": "c", "change": "added"},
           {**link(4, 1), "kind": "edge", "key": "d", "change": "removed"}]
    answer = {}

    def count(changes, kind):
        out = {}
        for c in changes:
            if c["kind"] == kind:
                out.setdefault(c["label"], {"kind": kind, "added": 0, "removed": 0, "changed": 0})[c["change"]] += 1
        return out

    def changes(route):
        route.fulfill(json={"labels": count(answer["is"], "vertex") | count(answer["is"], "edge"), "changes": answer["is"],
                            "truncated": False, "incomplete": [], "not_compared": []})

    def graph(route):
        route.fulfill(json={"graph": {"vertices": vertices, "edges": edges, "truncated": [], "denied": []}, "warning": None})
    with app(chromium, store, "#access?role=sales_north") as page:
        page.route("**/api/changes?*", changes)
        page.route("**/api/graph?*", graph)
        answer["is"] = crowd
        page.click("#nav a[data-view=loads]")
        settled(page)
        marks = look(page)
        sizes = [m["size"] for m in marks if m["node"]]
        assert len(sizes) == 120 and min(sizes) > 15 and max(sizes) == pytest.approx(min(sizes))
        assert all(len(line) < 60 for m in marks for line in m["said"].split("\n")) and "+2" in marks[0]["said"]
        for only in (None, "changed"):
            if only:
                page.click("#load-side [data-kind=changed]")
                assert page.locator("#load-side button.change").count() == 40
            named = boxes(page, "loadMap")
            assert len(named) >= 10
            for (a, ax1, ax2, ay1, ay2), (b, bx1, bx2, by1, by2) in combinations(named, 2):  # no name covers another
                assert min(ax2, bx2) - max(ax1, bx1) < 8 or min(ay2, by2) - max(ay1, by1) < 8, (a, b)  # 8: space around a text
        assert page.is_visible("text=Some names are left out") == (len(boxes(page, "loadMap")) < 40)

        answer["is"] = few
        page.reload()  # the page asks once for all loads
        settled(page)
        links = {m["said"]: m for m in look(page) if not m["node"]}
        assert {m["kind"] for m in links.values()} == {"added", "changed", "removed"}
        assert len({(m["color"], round(m["size"], 3), m["level"]) for m in links.values()}) == 1  # one look for all of them
        assert {k for k, m in links.items() if m["line"] == "dashed"} == {"− ORDERS_PRODUCT", "~ ORDERS_PRODUCT\nbefore"}
        links = {k: m for k, m in links.items() if m["kind"] == "changed"}
        assert set(links) == {f"~ ORDERS_PRODUCT\n{x}" for x in ("to: Thing 5 → Thing 2", "before", "price: 3 → 4  +1")}
        assert {m["kind"] for m in links.values()} == {"changed"}  # one change, not a removal and an addition
        assert links["~ ORDERS_PRODUCT\nbefore"]["line"] == "dashed"
        assert links["~ ORDERS_PRODUCT\nto: Thing 5 → Thing 2"]["line"] == "solid"
        assert min(m["size"] for m in links.values()) > 2
        page.click("#load-side button.change >> nth=0")
        assert page.inner_text(".oldnew tbody tr").split() == ["to", "Thing", "5", "→", "Thing", "2"]

        twin = {**link(2, 3), "kind": "edge", "change": "changed"}  # two links between the same nodes
        answer["is"] = [{**twin, "key": "a", "fields": {"price": [1, 2]}}, {**twin, "key": "a#2", "fields": {"price": [4, 5]}}]
        page.reload()
        settled(page)
        for i, said in enumerate(("1 → 2", "4 → 5")):
            page.click(f"#load-side button.change >> nth={i}")
            assert [" ".join(x.split()) for x in page.locator(".oldnew tbody tr").all_inner_texts()] == [f"price {said}"]
            page.click("#load-side button.close")
        page.evaluate("() => loadMap.cy.edges('.changed').emit('tap')")  # they are one line: both changes
        assert page.locator(".oldnew").count() == 2


def painted(page, graph="loadMap", root="#load-map"):
    """The changed, added and removed nodes that are on the screen, from its pixels: {kind: names}.

    Not from the data of the drawing, which can be right while the canvas still shows an earlier one. Fails when a
    ring of a change is painted anywhere but at a node that has it now.
    """
    page.wait_for_timeout(450)  # a view that glides, nodes that fade in
    page.locator(root).scroll_into_view_if_needed()
    page.mouse.move(2, 2)
    shot = base64.b64encode(page.locator(root).screenshot()).decode()
    found = page.evaluate("""async ([name, shot]) => {
        const picture = await createImageBitmap(new Blob([Uint8Array.from(atob(shot), (c) => c.charCodeAt(0))]));
        const paper = new OffscreenCanvas(picture.width, picture.height), pen = paper.getContext('2d'), { cy } = window[name];
        pen.drawImage(picture, 0, 0);
        const { data } = pen.getImageData(0, 0, picture.width, picture.height), scale = picture.width / cy.width();
        const ink = [0xc2, 0x41, 0x0c], out = { stray: 0, changed: [], added: [], removed: [] };
        const nodes = cy.nodes('.mark').map((n) => ({ text: n.data('text'), n: 0,
          r: n.renderedOuterWidth() / 2 + 8, ...n.renderedPosition(),
          kind: ['added', 'changed', 'removed'].find((k) => n.hasClass(k)) }));
        const lines = cy.edges('.mark').map((e) => [e.source().renderedPosition(), e.target().renderedPosition()]);
        const near = ([a, b], x, y) => {
          const [dx, dy] = [b.x - a.x, b.y - a.y];
          const t = Math.max(0, Math.min(1, ((x - a.x) * dx + (y - a.y) * dy) / (dx * dx + dy * dy || 1)));
          return Math.hypot(a.x + t * dx - x, a.y + t * dy - y) < 14; };
        for (let i = 0; i < data.length; i += 4) {
          if (ink.some((c, j) => Math.abs(data[i + j] - c) > 6)) continue;
          const x = (i / 4) % picture.width / scale, y = Math.floor(i / 4 / picture.width) / scale;
          const at = nodes.find((n) => Math.abs(n.x - x) < n.r && Math.abs(n.y - y) < n.r);
          if (at) at.n++; else if (!lines.some((l) => near(l, x, y))) out.stray++;
        }
        for (const n of nodes) if (n.n > 25) out[n.kind].push(n.text);
        for (const k of ['changed', 'added', 'removed']) out[k].sort();
        return out; }""", [graph, shot])
    assert found.pop("stray") == 0, "the ring of an earlier drawing is still on the canvas"
    return found


def test_every_load_that_is_picked_is_painted(chromium, store):  # noqa: F811
    """The canvas once kept the first load that was drawn, while the title, the list and the data moved on."""
    failed_run(store["admin"])  # between the second and the third load: not something to compare with
    third_load(store["admin"])
    second = {"changed": ["Ada L."], "added": [], "removed": []}
    with app(chromium, store, "#loads?role=sales_north") as page:
        title = lambda: page.inner_text("#drawn-title")  # noqa: E731
        third = painted(page)
        assert third["added"] == ["Lamp"] and len(third["removed"]) == 1 and third["changed"] == []
        assert title() == "2026-03-01, compared with 2026-02-01"  # the last load that succeeded

        def pick(at):
            page.click(f"[data-load='{at}']")
            settled(page)
        pick(T2)
        assert painted(page) == second and title() == "2026-02-01, compared with 2026-01-01"
        pick(T1)
        first = painted(page)
        assert "Ada" in first["added"] and first["changed"] == first["removed"] == []
        assert "first load" in title() and page.is_disabled("[data-step=prev]")
        pick(T3)
        assert painted(page) == third
        pick(T2)  # an earlier choice again
        assert painted(page) == second

        page.focus("[data-step=next]")  # the buttons, from the keyboard: they keep the focus from load to load
        page.keyboard.press("Enter")
        settled(page)
        assert painted(page) == third and page.is_disabled("[data-step=next]")
        assert page.evaluate("() => document.activeElement.dataset.step") == "prev"  # there is no next one
        for want in (second, first):
            page.keyboard.press("Enter")
            settled(page)
            assert painted(page) == want
        page.click("[data-step=next]")
        settled(page)
        assert painted(page) == second

        page.click("#nav a[data-view=access]")  # away, and back
        settled(page)
        page.click("#nav a[data-view=loads]")
        settled(page)
        assert painted(page) == second
        page.select_option("#role", "support")  # another role, which reads other rows
        settled(page)
        want = expected(store["admin"], "support", T1, T2).values()
        assert {k: len(v) for k, v in painted(page).items()} == {k: sum(c[k] for c in want) for k in second}
        page.select_option("#role", "sales_north")
        settled(page)
        assert painted(page) == second
        page.go_back()
        page.go_back()
        settled(page)
        assert painted(page) == second


STILL = """() => { const { cy } = loadMap; return {
    nodes: Object.fromEntries(cy.nodes().map((n) => [n.id(), [n.renderedPosition('x'), n.renderedPosition('y')]])),
    view: [cy.zoom(), cy.pan('x'), cy.pan('y')] }; }"""
SIDES = """() => [window.loadMapBefore, loadMap].filter(Boolean).map(({ cy }) => ({
    at: Object.fromEntries(cy.nodes().map((n) => [n.id(), [n.position('x'), n.position('y')]])),
    view: [cy.zoom(), cy.pan('x'), cy.pan('y')] }))"""


def test_loads_are_one_picture_that_stays_still(chromium, store):  # noqa: F811
    """From load to load, in any order, no node moves and the view does not either: only the marks change."""
    third_load(store["admin"])
    with app(chromium, store, "#loads?role=sales_north") as page:
        seen, sides = {}, {}
        places = page.evaluate("() => Object.fromEntries([...loadMap.places].map(([k, p]) => [k, [p.x, p.y]]))")

        def look_at(how):
            page.wait_for_timeout(400)
            now = page.evaluate(STILL)
            assert now["view"] == pytest.approx(seen.setdefault("view", now["view"])), how
            for k, at in now["nodes"].items():
                assert at == pytest.approx(seen.setdefault(k, at)), (how, k)

        def visit():
            for at in (T3, T2, T1, T3, T1, T2):  # back, and jumps
                page.click(f"[data-load='{at}']")
                settled(page)
                look_at(at)
            for step in ("prev", "next", "next", "prev"):
                page.click(f"[data-step={step}]")
                settled(page)
                look_at(step)
                page.click("[data-show=side]")
                page.wait_for_timeout(200)
                two = page.evaluate(SIDES)
                assert two[-1]["view"] == pytest.approx(sides.setdefault("view", two[-1]["view"])), step
                for side in two:
                    assert side["view"] == pytest.approx(two[-1]["view"]), step
                    for k, at in side["at"].items():  # the same place on both sides, in every load, and in Diff
                        assert at == pytest.approx(places[k]), (step, k)
                page.click("[data-show=diff]")
                look_at(f"{step}, back in diff")
        visit()
        assert len(seen) > 8
        page.click("text=Fit changes")  # only the reader moves the view
        page.click("[aria-label='Zoom in']")
        page.evaluate("() => { loadMap.cy.panBy({ x: 31, y: -17 }); loadMap.moved = true; }")
        seen.clear()
        visit()

        spots = "() => Object.fromEntries(loadMap.places)"
        was = page.evaluate(spots)
        read = {f"{label}|{k}" for label in LABELS for at in (T1, T2, T3)
                for k in rows(store["admin"], "sales_north", label, at) or {}}
        assert was.keys() == read  # a gap stands only for what the role itself reads in another load
        page.set_viewport_size({"width": 1000, "height": 700})
        page.goto(page.url.replace("at=", "was="))  # opened anew, at another load and on a smaller screen
        page.reload()
        settled(page)
        assert page.evaluate(spots) == was


def test_a_load_that_cannot_be_read_does_not_take_the_others_with_it(chromium, store):  # noqa: F811
    third_load(store["admin"])
    with running(serve(store["admin"], "shopgraph", port=0)) as url:
        # not opened(): the refused answer is an error in the console
        page = chromium.new_page(viewport={"width": 1280, "height": 860})
        try:
            page.route(f"**/api/changes?*from={T1[:10]}*", lambda r: r.fulfill(status=400, json={"error": "too slow"}))
            page.goto(url + "#loads?role=sales_north")
            settled(page)
            assert painted(page)["added"] == ["Lamp"]
            page.click("[data-step=prev]")
            page.wait_for_selector("#load-side >> text=too slow")
            page.unroute(f"**/api/changes?*from={T1[:10]}*")
            page.click("#load-side button")
            page.wait_for_selector("#load-side button.change")
            settled(page)
            assert painted(page)["changed"] == ["Ada L."]
        finally:
            page.close()


def sides(page):
    """The names of the marked nodes on the left and on the right."""
    return [{m["said"] for m in look(page, g) if m["node"]} for g in ("loadMapBefore", "loadMap")]


def test_side_by_side_shows_both_loads_whole(chromium, store):  # noqa: F811
    third_load(store["admin"])
    none = {"changed": [], "added": [], "removed": []}
    left = lambda: painted(page, "loadMapBefore", "#load-map-before")  # noqa: E731
    with app(chromium, store, "#loads?role=sales_north") as page:
        assert page.locator("#load-modes button").all_inner_texts() == ["Diff", "Side by side"]
        assert page.get_attribute("[data-show=diff]", "aria-pressed") == "true" and not page.query_selector("#load-map-before")
        gone = painted(page)["removed"][0]
        page.click("[data-show=side]")
        assert page.get_attribute("[data-show=side]", "aria-pressed") == "true"
        assert page.locator(".pane h3").all_inner_texts() == ["2026-02-01, the load before", "2026-03-01, the load you picked"]
        assert sides(page) == [{gone}, {"Lamp"}]  # removed on the left only, added on the right only
        assert left() == none | {"removed": [gone]} and painted(page) == none | {"added": ["Lamp"]}
        for name, at in (("loadMapBefore", T2), ("loadMap", T3)):
            drawn = page.evaluate("""(g) => { const { cy } = window[g]; return {
                ids: cy.nodes().map((n) => n.id()), faint: cy.elements().filter((e) => e.numericStyle('opacity') < 1).length,
                named: cy.nodes('.mark').every((n) => n.style('label')) }; }""", name)
            read = {f"{label}|{k}" for label in LABELS for k in rows(store["admin"], "sales_north", label, at) or {}}
            assert set(drawn["ids"]) == read and drawn["faint"] == 0 and drawn["named"]  # the whole graph of that date
            for m in look(page, name):
                assert m["line"] == "solid" and (not m["node"] or (m["ring"] < 2.5 and m["size"] < 20))
        texts = [page.get_attribute(f"#{x}", "aria-label") for x in ("load-map-before", "load-map")]
        assert "2026-02-01" in texts[0] and "2026-03-01" in texts[1]

        page.click("[data-step=prev]")  # the choice stays for the next load
        settled(page)
        assert sides(page) == [{"Ada"}, {"Ada L."}]  # the old name, and the new one
        assert left() == none | {"changed": ["Ada"]} and painted(page) == none | {"changed": ["Ada L."]}
        page.focus("#load-side button.change")
        lit = "() => [loadMapBefore, loadMap].map((g) => g.cy.nodes('.lit.mark').map((n) => n.data('text')))"
        assert page.evaluate(lit) == [["Ada"], ["Ada L."]]  # a row of the list points at both
        page.evaluate("() => loadMapBefore.cy.nodes('.changed').emit('tap')")
        assert page.inner_text(".oldnew tbody tr").split() == ["name", "Ada", "→", "Ada", "L."]
        page.click("#load-side button.close")

        page.click("[data-step=prev]")
        settled(page)
        assert page.query_selector("#load-map-before") is None
        assert page.inner_text(".pane h3 >> nth=0") == "No load before this one"
        assert "2026-01-01 is the first" in page.inner_text("#no-before") and "Ada" in painted(page)["added"]
        page.click("[data-step=next]")
        settled(page)
        assert left() == none | {"changed": ["Ada"]}

        page.select_option("#role", "finance")  # who reads the card number
        settled(page)
        page.click(f"[data-load='{T3}']")
        settled(page)
        (old,), (new,) = [{x for x in side if x.split()[-1].isdigit()} for side in sides(page)]
        assert new.endswith(" 0000") and not old.endswith(" 0000") and old.split()[:-1] == new.split()[:-1]


def test_the_two_sides_move_together(chromium, store):  # noqa: F811
    third_load(store["admin"])
    with app(chromium, store, f"#loads?role=sales_north&at={T2.replace('+', '%2B')}") as page:
        page.click("[data-show=side]")
        page.wait_for_timeout(300)

        def view():
            page.wait_for_timeout(350)
            a, b = [x["view"] for x in page.evaluate(SIDES)]
            assert a == pytest.approx(b)
            return b
        whole = view()
        page.click("[aria-label='Zoom in']")
        near = view()
        assert near[0] == pytest.approx(1.3 * whole[0])
        for root in ("#load-map-before", "#load-map"):  # drag either one
            was = view()
            page.locator(root).scroll_into_view_if_needed()
            box = page.locator(root).bounding_box()
            x, y = page.evaluate("""(id) => { const { cy } = id === '#load-map' ? loadMap : loadMapBefore;
                const free = (x, y) => cy.nodes().every((n) =>
                  Math.hypot(n.renderedPosition('x') - x, n.renderedPosition('y') - y) > 40);
                for (let x = 20; x < cy.width(); x += 15) for (let y = 20; y < cy.height(); y += 15)
                  if (free(x, y)) return [x, y]; }""", root)
            page.mouse.move(box["x"] + x, box["y"] + y)
            page.mouse.down()
            page.mouse.move(box["x"] + x + 30, box["y"] + y + 20, steps=4)
            page.mouse.up()
            now = view()
            assert now[1] - was[1] == pytest.approx(30, abs=6) and now[2] - was[2] == pytest.approx(20, abs=6)
        mine = view()
        page.click("[data-step=next]")
        settled(page)
        assert view() == pytest.approx(mine)  # the next load at the same spot
        page.click("[data-show=diff]")
        page.click("[data-show=side]")
        assert view() == pytest.approx(mine)
        page.click("text=Fit changes")
        assert view()[0] > whole[0]
        page.click("text=Fit all")
        assert view() == pytest.approx(whole)
        tops = "() => [...document.querySelectorAll('.pane')].map((p) => p.getBoundingClientRect())"
        tops += ".map((b) => [b.left, b.top, b.right])"
        (l1, t1, _), (l2, t2, _) = page.evaluate(tops)
        assert t1 == t2 and l2 > l1
        page.set_viewport_size({"width": 420, "height": 860})  # one above the other, and each whole
        view()
        (l1, t1, r1), (l2, t2, _) = page.evaluate(tops)
        assert l1 == l2 and t2 > t1 + 200
        assert page.evaluate("() => loadMap.root.clientWidth") <= r1 - l1
        ends = page.evaluate("() => [...loadMap.places.values()].map((p) => p.x * loadMap.cy.zoom() + loadMap.cy.pan('x'))")
        assert min(ends) > 0 and max(ends) < r1 - l1


def test_graphs_are_let_go_and_drawn_anew(chromium, store):  # noqa: F811
    """Switching the view while stepping: what is on the screen is always the load that was picked, and no old graph lives on."""
    third_load(store["admin"])
    none = {"changed": [], "added": [], "removed": []}
    hold = "() => { window.old = [window.loadMapBefore, window.loadMap].filter(Boolean).map((g) => g.cy); return old.length; }"
    dead = lambda: page.evaluate("() => old.every((cy) => cy.destroyed())")  # noqa: E731
    left = lambda: painted(page, "loadMapBefore", "#load-map-before")  # noqa: E731
    with app(chromium, store, "#loads?role=sales_north") as page:
        third = painted(page)
        for _ in range(2):
            assert page.evaluate(hold) == 1
            page.click("[data-show=side]")
            assert dead() and painted(page) == third | {"removed": []} and left() == third | {"added": []}
            page.click("[data-step=prev]")
            settled(page)
            assert painted(page) == none | {"changed": ["Ada L."]} and left() == none | {"changed": ["Ada"]}
            assert page.evaluate(hold) == 2
            page.click("[data-show=diff]")
            assert dead() and painted(page) == none | {"changed": ["Ada L."]}
            page.click("[data-step=next]")
            settled(page)
            assert painted(page) == third
        page.click("[data-show=side]")
        assert page.evaluate(hold) == 2
        page.click("#nav a[data-view=access]")
        settled(page)
        assert dead() and page.evaluate("() => !window.loadMap && !window.loadMapBefore && !document.querySelector('#load-map')")
        page.click("#nav a[data-view=loads]")
        settled(page)
        assert painted(page) == third | {"removed": []} and left() == third | {"added": []}


def test_explore_paints_each_comparison_and_instant(chromium, store):  # noqa: F811
    third_load(store["admin"])
    none = {"changed": [], "added": [], "removed": []}
    second = none | {"changed": ["Ada L."]}
    see = lambda: painted(page, "explore", "#cy")  # noqa: E731
    with app(chromium, store, "#explore?role=sales_north") as page:
        def to(**state):
            view = "#explore?" + "&".join(f"{k}={v.replace('+', '%2B')}" for k, v in state.items())
            page.evaluate("(h) => { location.hash = h; }", view)
            page.wait_for_timeout(100)
            settled(page)
        to(role="sales_north", **{"from": T1, "at": T2})
        assert see() == second
        to(role="sales_north", **{"from": T2})
        third = see()
        assert third["added"] == ["Lamp"] and len(third["removed"]) == 1 and third["changed"] == []
        page.click("#nav a[data-view=loads]")
        settled(page)
        assert painted(page) == third
        page.click("#nav a[data-view=explore]")  # the menu opens it without a comparison
        settled(page)
        assert see() == none
        to(role="sales_north", **{"from": T2})
        assert see() == third
        page.click("#compare-toggle")
        settled(page)
        assert see() == none
        to(role="sales_north", at=T1)
        assert see() == none
        to(role="sales_north", **{"from": T1, "at": T2})
        assert see() == second


def test_a_static_copy_draws_both_also_at_a_past_instant(chromium, store, tmp_path):  # noqa: F811
    third_load(store["admin"])
    scenarios = tmp_path / "s.json"
    ask = {"sql": 'SELECT count(*) AS n FROM "Customers"'} if "olaf" not in store else {
        "cypher": "MATCH (c:Customers) RETURN count(c)", "columns": ["n"]}
    two = [{"role": "sales_north"}, {"role": "support"}]
    scenarios.write_text(json.dumps([{"title": "t", **ask, "runs": two}]), encoding="utf-8")
    export(store["admin"], "shopgraph", str(tmp_path / "site"), str(scenarios))
    a = json.loads((tmp_path / "site" / "data" / "access-support-now.json").read_text(encoding="utf-8"))
    names = {r["role"] for r in a["roles"]}  # not every login of the server
    assert {r["role"] for r in a["roles"] if r["can_view_as"]} == {"sales_north", "support"} and "nina" not in names

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    host = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path / "site")))
    with running(host) as url, opened(chromium, f"{url}#access?role=sales_north&at={T1.replace('+', '%2B')}") as page:
        page.click("#access-side [data-label=Customers]")
        page.wait_for_selector("#grant-check .tag")
        assert page.inner_text("#grant-rows") == str(len(rows(store["admin"], "sales_north", "Customers", T1)))
        assert "Matches" in page.inner_text("#grant-check") and "2026-01-01" in page.inner_text("#main .matrix-at")
        page.evaluate("() => accessMap.getElementById('role:finance').emit('tap')")  # not in the copy: its lines only
        assert "What finance may read" in page.inner_text("#access-side") and page.input_value("#role") == "sales_north"
        page.click("#nav a[data-view=loads]")
        settled(page)
        assert len(page.query_selector_all(".per")) == 3 and page.query_selector(".per.on").get_attribute("data-load") == T1
        page.click(f"[data-load='{T2}']")
        settled(page)
        assert page.evaluate("() => loadMap.cy.nodes('.changed').map((n) => n.data('text'))") == ["Ada L."]
        assert [m["said"] for m in look(page)] == ["~ Ada L.\nname: Ada → Ada L."]
        page.click("[data-show=side]")
        assert sides(page) == [{"Ada"}, {"Ada L."}]
