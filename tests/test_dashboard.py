"""The dashboard shows what roles see, and only to the local browser that asks for it."""

import hashlib
import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime

import pytest
from test_mcp import served  # noqa: F401  (fixture)

from governed_ontology import db, governance, loader
from governed_ontology.dashboard import DashboardError, Data, export, serve, web_files

pytestmark = pytest.mark.integration


def test_overview_counts_follow_the_role_and_time(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    o = d.overview(role="sales_north")
    by = {l["label"]: l["visible"] for l in o["labels"]}
    assert o["viewing_as"] == "sales_north" and o["applied_version"] == 1
    assert by["Customers"] == 2 and by["Payments"] is None  # row ACL north only; payments not granted
    assert o["last_load"]["as_of"].startswith("2026-02-01")
    past = {l["label"]: l["visible"] for l in d.overview(role="sales_north", as_of="2026-01-15")["labels"]}
    assert past["Customers"] == 2
    with pytest.raises(DashboardError, match="identifier"):
        d.overview(role="x; DROP")


def test_a_reader_learns_when_the_loads_ran_but_not_what_they_wrote(served):  # noqa: F811
    """What a load wrote counts rows of labels the role may not read."""
    admin = Data(served["admin"], "shopgraph")
    assert admin.history()["loads"][0]["stats"] and admin.overview()["last_load"]["loaded_by"] == "postgres"
    for d, role in ((admin, "sales_north"), (Data(served["nina"], "shopgraph"), None)):
        o = d.overview(role)
        assert o["last_load"]["as_of"].startswith("2026-02-01") and o["last_load"]["loaded_by"] is None
        assert o["last_load_error"] is None
        h = d.history(role)
        assert len(h["loads"]) == 2 and all(l["stats"] is None and l["loaded_by"] is None for l in h["loads"])
        assert set(h["series"].get("Payments", [None])) == {None}


def test_a_login_that_bypasses_row_level_security_sees_each_row_once(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    by = {l["label"]: l["visible"] for l in d.overview()["labels"]}
    assert by["Customers"] == 3 and by["Orders"] == 3  # Ada has two versions in the table
    names = {v["text"] for v in d.graph_at(None, "2026-01-01T00:00:00+00:00")["graph"]["vertices"] if v["label"] == "Customers"}
    assert names == {"Ada", "Brook", "Cyd"}
    assert {v["text"] for v in d.graph_at()["graph"]["vertices"] if v["label"] == "Customers"} == {"Ada L.", "Brook", "Cyd"}
    assert d.graph_at(None, known_at="2000-01-01")["graph"]["vertices"] == []
    s = d.session()
    assert s["bypasses_rls"] and s["start_as"] in set(s["roles"]) - {"graph_admin", "ontology_owner", "reviewer"}
    nina = Data(served["nina"], "shopgraph").session()
    assert not nina["bypasses_rls"] and nina["start_as"] is None and "finance" not in nina["roles"]


def move_cyd(dsn):
    """Cyd moves from north to south, so what each region's team may read of the past changes too."""
    with db.connect(dsn) as conn:
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'south_desk') THEN "
                     "CREATE ROLE south_desk IN ROLE sales, region_south; END IF; END $$")
        conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")
        loader.load(conn, conn, governance.applied_spec(conn, "shopgraph"), datetime(2026, 3, 1, tzinfo=UTC))


def test_a_node_and_its_history_stay_within_the_role(served):  # noqa: F811
    move_cyd(served["admin"])
    d = Data(served["admin"], "shopgraph")
    cyd = d.node("Customers", "[3]", "south_desk")
    assert cyd["vertex"]["properties"]["region"] == "south" and cyd["vertex"]["group"] == "south"
    assert [(e["at"][:10], e["change"]) for e in cyd["history"]["events"]] == [("2026-03-01", "added")]
    assert "north" not in json.dumps(cyd)  # not where the row was before it came into reach
    gone = d.node("Customers", "[3]", "sales_north")
    assert gone["vertex"] is None and "south" not in json.dumps(gone)
    ada = d.node("Customers", "[1]", "sales_north")["history"]["events"]
    assert [e["change"] for e in ada] == ["changed", "added"] and ada[0]["fields"] == {"name": ["Ada", "Ada L."]}
    with pytest.raises(DashboardError, match="permission denied"):
        d.node("Payments", "[1000]", "sales_north")
    with pytest.raises(DashboardError, match="no vertex label"):
        d.node("ORDERS_CUSTOMER", "[1]", "sales_north")


def test_neighbours_and_search_stay_within_the_role(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    near = d.neighbours("Orders", "[101]", "sales_north")["graph"]  # Brook's order, and Brook is in the south
    assert {v["label"] for v in near["vertices"]} == {"Orders", "Products"}
    assert all(e["label"] != "ORDERS_CUSTOMER" for e in near["edges"])
    with pytest.raises(DashboardError, match="no such vertex"):
        d.neighbours("Customers", "[2]", "sales_north")
    assert [v["text"] for v in d.search("ada", "sales_north")["found"]] == ["Ada L."]
    assert [v["text"] for v in d.search("ada", "sales_north", "2026-01-15")["found"]] == ["Ada"]
    assert d.search("brook", "sales_north")["found"] == [] and d.search("  ")["found"] == []
    assert d.search("%", "sales_north")["found"] == []  # a wildcard is text here
    assert d.search("4242", "sales_north")["found"] == [] and d.search("[1000]", "finance")["found"]


def test_activity_counts_what_each_load_changed_for_the_role(served):  # noqa: F811
    move_cyd(served["admin"])
    d = Data(served["admin"], "shopgraph")

    def by_month(role):
        return {l["as_of"][5:7]: (l["added"], l["removed"], l["changed"]) for l in d.activity(role)["loads"]}
    # the past needs the access of today too, so Cyd is not in the north's past any more: nothing left it
    assert by_month("sales_north")["02"] == (0, 0, 1) and by_month("sales_north")["03"] == (0, 0, 0)
    assert by_month("south_desk")["02"] == (0, 0, 0) and by_month("south_desk")["03"] == (1, 0, 0)
    assert d.activity("reviewer") == {"loads": [], "partial": False}


def test_matrix_and_audit(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    m = d.matrix(roles=["sales_north", "support", "finance"], with_audit=True)
    rows = {r["role"]: r["cells"] for r in m["rows"]}
    assert rows["sales_north"]["Customers"] == 2 and rows["sales_north"]["Payments"] is None
    assert rows["finance"]["Payments"] == 2
    assert m["audit_error"] is None
    assert all(not v.startswith("leak") for probes in m["audit"].values() for v in probes.values())


def test_a_reader_login_cannot_view_as_other_roles(served):  # noqa: F811
    d = Data(served["nina"], "shopgraph")
    m = d.matrix(roles=["sales", "finance"])
    rows = {r["role"]: r for r in m["rows"]}
    assert rows["sales"]["can_view_as"] and not rows["finance"]["can_view_as"]
    # a reader login gets the shapes of the labels it may read, not the whole spec
    assert "Payments" not in m["labels"] and "Customers" in m["labels"]
    assert rows["finance"]["cells"]["Customers"] == "n/a"
    with pytest.raises(DashboardError, match="permission denied"):
        d.query("MATCH (p:Payments) RETURN p", None, "finance", None)


def test_versions_diff_history_query(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    assert d.versions()["versions"][0]["status"] == "certified"
    assert d.diff(1, 1) == {"changes": []}
    h = d.history(role="sales_north")
    assert [l["as_of"][:10] for l in h["loads"]] == ["2026-01-01", "2026-02-01"]
    assert h["series"]["Customers"] == [2, 2]
    q = d.query("MATCH (c:Customers) RETURN c.name", "2026-01-15", "sales_north", None)
    assert sorted(r["result"] for r in q["rows"]) == ["Ada", "Cyd"]
    with pytest.raises(DashboardError, match="only read"):
        d.query("CREATE (:Customers)", None, None, None)


@pytest.fixture
def running(served):  # noqa: F811
    server = serve(served["admin"], "shopgraph", port=0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def call(url, headers=None, data=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_http_guards(running):
    status, body = call(running + "/")
    assert status == 200 and b"governed-ontology" in body
    # API calls need the page's header, so another site cannot read them through the browser
    assert call(running + "/api/overview")[0] == 403
    status, body = call(running + "/api/overview", {"X-Governed-Ontology": "1"})
    assert status == 200 and json.loads(body)["graph"] == "shopgraph"
    # a request addressed to another host name (DNS rebinding) is refused
    assert call(running + "/", {"Host": "evil.example:80"})[0] == 403
    status, body = call(running + "/api/query", {"X-Governed-Ontology": "1", "Content-Type": "application/json"},
                        json.dumps({"cypher": "MATCH (c:Customers) RETURN c.name", "role": "sales_north"}).encode())
    assert status == 200 and len(json.loads(body)["rows"]) == 2
    status, body = call(running + "/api/query", {"X-Governed-Ontology": "1"},
                        json.dumps({"cypher": "MATCH (n) DELETE n"}).encode())
    assert status == 400 and b"only read" in body


def test_the_app_is_served_whole_and_nothing_else_is(running):
    for name in web_files():
        assert call(f"{running}/{name}")[0] == 200, name
    assert call(running + "/app/../dashboard.py", {"X-Governed-Ontology": "1"})[0] == 404
    assert call(running + "/dashboard.py", {"X-Governed-Ontology": "1"})[0] == 404
    assert call(running + "/app/app.js", {"Host": "evil.example"})[0] == 403
    with urllib.request.urlopen(running + "/") as r:
        policy = r.headers["Content-Security-Policy"]
    assert "unsafe" not in policy and "default-src 'self'" in policy
    vendored = web_files()["app/vendor/cytoscape.min.js"]
    assert hashlib.sha256(vendored).hexdigest() in web_files()["app/vendor/README.txt"].decode()


def test_an_unreachable_store_is_reported_not_dropped(running, monkeypatch):
    import governed_ontology.dashboard as dash

    def down(*a, **k):
        raise OSError("neo4j is unreachable")  # drivers have error classes of their own
    monkeypatch.setattr(dash.backend, "for_connection", down)
    status, body = call(running + "/api/overview", {"X-Governed-Ontology": "1"})
    assert status == 502 and "neo4j is unreachable" in json.loads(body)["error"]


def test_allowed_host_accepts_a_forwarded_loopback_port(served):  # noqa: F811
    server = serve(served["admin"], "shopgraph", port=0, allowed_hosts=("localhost:9000",))
    url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert call(url + "/", {"Host": "localhost:9000"})[0] == 200
        assert call(url + "/", {"Host": "localhost:9001"})[0] == 403
        assert call(url + "/", {"Host": "evil.example:9000"})[0] == 403
        assert call(url + "/", {"Host": "localhost"})[0] == 403  # port 80 was not allowed
    finally:
        server.shutdown()
        server.server_close()
    server = serve(served["admin"], "shopgraph", port=0, allowed_hosts=("localhost:80",))
    url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert call(url + "/", {"Host": "localhost"})[0] == 200  # the browser drops :80
    finally:
        server.shutdown()
        server.server_close()
    for bad in ("evil.example:9000", "0.0.0.0:9000", "localhost", "localhost:http", "localhost:70000"):
        with pytest.raises(ValueError, match="loopback"):
            serve(served["admin"], "shopgraph", port=0, allowed_hosts=(bad,))


def test_compare_runs_one_query_per_role_and_time(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    runs = d.compare("MATCH (c:Customers) RETURN c.name", None, [
        {"label": "north now", "role": "sales_north"},
        {"label": "north in January", "role": "sales_north", "as_of": "2026-01-15"},
        {"label": "known before any load", "role": "sales_north", "known_at": "2000-01-01"},
        {"role": "finance"},
    ])["runs"]
    by = {r["label"]: r for r in runs}
    assert sorted(x["result"] for x in by["north now"]["rows"]) == ["Ada L.", "Cyd"]
    assert sorted(x["result"] for x in by["north in January"]["rows"]) == ["Ada", "Cyd"]
    assert by["known before any load"]["rows"] == []
    assert by["finance"]["rows"] == []  # granted Customers, but in no region role
    assert 'SET LOCAL ROLE "sales_north";' in by["north in January"]["settings"]
    assert "SET LOCAL governed_ontology.as_of = '2026-01-15';" in by["north in January"]["settings"]
    denied = d.compare("MATCH (p:Payments) RETURN p", None, [{"role": "sales_north"}])["runs"][0]
    assert "permission denied" in denied["error"]
    with pytest.raises(DashboardError, match="identifier"):
        d.compare("MATCH (n) RETURN n", None, [{"role": "x; DROP"}])
    with pytest.raises(DashboardError, match="at least one"):
        d.compare("MATCH (n) RETURN n", None, [])


def test_derived_scenarios_follow_the_spec_and_the_load_log(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    s = d.scenarios()
    assert s["source"] == "derived"
    by = {sc["title"]: sc for sc in s["scenarios"]}
    assert {r["role"] for r in by["Access by role"]["runs"]} >= {"sales", "support", "finance"}
    assert [r["as_of"][:10] for r in by["Valid time (as_of)"]["runs"]] == ["2026-01-01", "2026-02-01"]
    known = by["Transaction time (known_at)"]["runs"]
    assert [r["label"] for r in known] == ["known before the 2026-02-01 load", "known now"]
    # a reader login gets no reader lists: the roles it can act as instead, so every scenario has runs
    mine = {sc["title"]: sc for sc in Data(served["nina"], "shopgraph").scenarios()["scenarios"]}
    assert {r["role"] for r in mine["Access by role"]["runs"]} >= {"nina", "sales"}
    assert "finance" not in {r["role"] for r in mine["Access by role"]["runs"]}
    for sc in s["scenarios"]:  # every derived scenario runs
        assert all("rows" in r or "error" in r for r in d.compare(sc["cypher"], sc["columns"], sc["runs"])["runs"])


def test_scenarios_file(served, tmp_path):  # noqa: F811
    from governed_ontology.dashboard import load_scenarios
    f = tmp_path / "s.json"
    f.write_text(json.dumps([{"title": "t", "cypher": "MATCH (c:Customers) RETURN c.name",
                              "runs": [{"label": "n", "role": "sales_north", "as_of": "2026-01-15"}]}]), encoding="utf-8")
    sc = load_scenarios(str(f))
    assert sc[0]["columns"] == ["result"] and sc[0]["runs"][0]["role"] == "sales_north"
    assert Data(served["admin"], "shopgraph", sc).scenarios() == {"source": "file", "scenarios": sc}
    for bad in ([{"title": "t"}], {"title": "t"}, [{"title": "t", "cypher": "x", "runs": [{"as_of": "soon"}]}],
                [{"title": "t", "cypher": "x", "runs": [{}], "labels": ["a b"]}]):
        f.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(DashboardError):
            load_scenarios(str(f))


def test_http_scenarios_and_compare(running):
    h = {"X-Governed-Ontology": "1", "Content-Type": "application/json"}
    status, body = call(running + "/api/scenarios", h)
    assert status == 200 and json.loads(body)["scenarios"]
    status, body = call(running + "/api/compare", h, json.dumps({
        "cypher": "MATCH (c:Customers) RETURN c.name, c.region", "columns": "name, region",
        "runs": [{"role": "sales_north"}, {"role": "support", "known_at": "2026-01-15"}]}).encode())
    runs = json.loads(body)["runs"]
    assert status == 200 and len(runs[0]["rows"]) == 2 and set(runs[0]["rows"][0]) == {"name", "region"}
    status, body = call(running + "/api/query", h, json.dumps({
        "cypher": "MATCH (c:Customers) RETURN c.name", "role": "sales_north", "known_at": "2000-01-01"}).encode())
    assert status == 200 and json.loads(body)["rows"] == []
    assert call(running + "/api/compare", h, b"not json")[0] == 400


def test_compare_draws_what_each_run_can_see(served):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    runs = {r["label"]: r["graph"] for r in d.compare("MATCH (c:Customers) RETURN c.name", None, [
        {"label": "north", "role": "sales_north"}, {"label": "support", "role": "support"},
        {"label": "north in January", "role": "sales_north", "as_of": "2026-01-15"}], ["Orders", "Customers"])["runs"]}
    north = runs["north"]
    assert north["labels"] == ["Orders", "Customers"] and north["denied"] == []
    assert sorted(v["text"] for v in north["vertices"] if v["label"] == "Customers") == ["Ada L.", "Cyd"]
    assert {v["group"] for v in north["vertices"] if v["label"] == "Customers"} == {"north"}
    assert north["edges"] and all(e["to"][0] == "Customers" for e in north["edges"])
    assert [x["label"] for x in runs["support"]["denied"]] == ["Orders"] and runs["support"]["edges"] == []
    assert "Ada" in {v["text"] for v in runs["north in January"]["vertices"]}
    # vertices keep their source key across versions, so the page can put them in the same place
    assert {v["key"] for v in runs["north"]["vertices"]} == {v["key"] for v in runs["north in January"]["vertices"]}


def test_drawing_samples_are_marked_and_edges_stay_among_drawn_vertices(served, monkeypatch):  # noqa: F811
    import governed_ontology.dashboard as dash
    monkeypatch.setattr(dash, "MAX_DRAW", 1)
    g = Data(served["admin"], "shopgraph").compare(
        "MATCH (c:Customers) RETURN c.name", None, [{"role": "sales_north"}], ["Orders", "Customers"])["runs"][0]["graph"]
    assert set(g["truncated"]) == {"Orders", "Customers"}
    drawn = {(v["label"], v["key"]) for v in g["vertices"]}
    assert len(drawn) == 2
    assert all(tuple(e["from"]) in drawn and tuple(e["to"]) in drawn for e in g["edges"])


def test_export_writes_every_answer_the_static_page_reads(served, tmp_path):  # noqa: F811
    from governed_ontology.dashboard import export

    sc = tmp_path / "sc.json"
    sc.write_text(json.dumps([{"title": "t", "cypher": "MATCH (c:Customers) RETURN c.name", "columns": ["name"],
                               "labels": ["Customers"],
                               "runs": [{"role": "sales_north"}, {"role": "support", "as_of": "2026-01-15"}]}]), encoding="utf-8")
    site = tmp_path / "site"
    (site / "data").mkdir(parents=True)
    (site / "data" / "compare-9.json").write_text("{}", encoding="utf-8")  # left from an earlier export
    files = export(served["admin"], "shopgraph", str(site), str(sc))
    assert set(files) == {str(p.relative_to(site)) for p in site.rglob("*") if p.is_file()}
    assert 'data-static="1"' in (site / "index.html").read_text(encoding="utf-8")
    data = site / "data"
    assert json.loads((data / "static.json").read_text(encoding="utf-8")) == {"roles": ["sales_north", "support"]}
    assert json.loads((data / "overview-sales_north.json").read_text(encoding="utf-8"))["viewing_as"] == "sales_north"
    run = json.loads((data / "compare-0.json").read_text(encoding="utf-8"))["runs"]
    assert [r["label"] for r in run] == ["sales_north", "support"] and run[0]["rows"]
    assert (data / "diff-1-1.json").exists() and (data / "matrix-audit.json").exists()


def test_the_timeline_opens_the_graph_of_an_instant(served, tmp_path):  # noqa: F811
    from governed_ontology import instants
    with db.connect(served["admin"]) as conn:
        loads = [t for t, in conn.execute("SELECT as_of FROM governed_ontology.load_log ORDER BY as_of")]
        instants.add_tag(conn, "shopgraph", "first", loads[0], "a note")
    d = Data(served["admin"], "shopgraph")
    events = d.timeline("sales_north")["events"]
    assert {e["kind"] for e in events} == {"tag", "load", "approved", "applied"}
    g = d.graph_at("sales_north", events[-1]["as_of"])
    drawn = {v["text"] for v in g["graph"]["vertices"] if v["label"] == "Customers"}
    assert drawn == {"Ada", "Cyd"} and "Payments" not in g["graph"]["labels"] and g["warning"] is None
    assert any(e["label"] == "ORDERS_CUSTOMER" for e in g["graph"]["edges"])


def test_the_page_compares_two_instants(served, tmp_path):  # noqa: F811
    d = Data(served["admin"], "shopgraph")
    loads = [e["as_of"] for e in d.timeline("sales_north")["events"] if e["kind"] == "load"]
    c = d.changes(loads[-1], loads[0], "sales_north")
    assert c["labels"] and c["viewing_as"] == "sales_north" and "Payments" not in c["labels"]
    with pytest.raises(DashboardError, match="name of a tag"):
        d.changes("nowhere", None, "sales_north")
    export(served["admin"], "shopgraph", str(tmp_path))
    # as the page asks for it: places in the list of instants, the older first
    for role in json.loads((tmp_path / "data" / "static.json").read_text(encoding="utf-8"))["roles"] or [None]:
        name = f"changes{'-' + role if role else ''}-{len(loads) - 1}-0.json"
        copy = json.loads((tmp_path / "data" / name).read_text(encoding="utf-8"))
        assert copy == json.loads(json.dumps(d.changes(loads[-1], loads[0], role), default=str))

