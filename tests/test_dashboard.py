"""The dashboard shows what roles see, and only to the local browser that asks for it."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from governed_ontology.dashboard import Data, DashboardError, serve

from test_mcp import served  # noqa: F401  (fixture)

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
