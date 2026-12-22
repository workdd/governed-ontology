"""The MCP tools act as the login role and never widen what it can see."""

import asyncio

import psycopg
import pytest
from test_e2e import T1, T2, drafted, roles

from governed_ontology import db, governance, loader
from governed_ontology.cli import apply_spec
from governed_ontology.mcp_server import _WRITE, ToolError, Tools, Unreachable, _strip_comments, build
from governed_ontology.spec import Meaning, Term


def test_write_clauses_are_found_outside_strings_and_comments():
    assert _WRITE.search(_strip_comments("MATCH (n) DETACH DELETE n"))
    assert _WRITE.search(_strip_comments("MATCH (n) set n.x = 1"))
    assert not _WRITE.search(_strip_comments("MATCH (n {note: 'CREATE me'}) RETURN n // SET later"))


@pytest.fixture
def served(database):
    """The shop graph applied, approved and loaded at T1 and T2, and a login per reader."""
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        governance.install(conn)
        governance.propose(conn, spec)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE reviewer")
            governance.approve(conn, spec.graph, spec.version)
        apply_spec(conn, spec)
        governance.record_apply(conn, spec)
        loader.load(conn, conn, spec, T1)
        conn.execute("UPDATE shop.customers SET name = 'Ada L.' WHERE name = 'Ada'")
        loader.load(conn, conn, spec, T2)
        conn.execute("""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nina') THEN
              CREATE ROLE nina LOGIN PASSWORD 'nina' IN ROLE sales, region_north; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'olaf') THEN
              CREATE ROLE olaf LOGIN PASSWORD 'olaf' IN ROLE finance, graph_admin; END IF; END $$""")
    host = database.split("@", 1)[1]
    return {"nina": f"postgresql://nina:nina@{host}", "olaf": f"postgresql://olaf:olaf@{host}", "admin": database}


def names(t: Tools, as_of=None):
    rows = t.query("MATCH (c:Customers) RETURN c.name", as_of=as_of)["rows"]
    return sorted(r["result"] for r in rows)


@pytest.mark.integration
def test_reader_sees_only_its_rows_and_labels(served):
    nina = Tools(served["nina"], "shopgraph")
    assert nina.whoami()["user"] == "nina"
    assert names(nina) == ["Ada L.", "Cyd"]  # region_north only
    readable = {l["label"] for l in nina.labels()}
    assert "Customers" in readable and "Payments" not in readable
    customers = next(l for l in nina.labels() if l["label"] == "Customers")
    assert customers["row_acl"] == "region" and "name" in customers["properties"]
    with pytest.raises(ToolError, match="permission denied"):
        nina.query("MATCH (p:Payments) RETURN p")
    # unlabeled patterns go through the parent tables and stay filtered
    got = nina.query("MATCH (n) RETURN labels(n)", max_rows=1000)["rows"]
    assert all(r["result"] != ["Payments"] for r in got)


@pytest.mark.integration
def test_as_of_reads_the_past(served):
    nina = Tools(served["nina"], "shopgraph")
    assert names(nina, as_of="2026-01-15") == ["Ada", "Cyd"]
    assert names(nina, as_of="2026-02-15") == ["Ada L.", "Cyd"]
    with pytest.raises(ToolError, match="ISO 8601"):
        nina.query("MATCH (c:Customers) RETURN c", as_of="last week")


@pytest.mark.integration
def test_writes_are_refused_even_for_a_powerful_login(served):
    admin = Tools(served["admin"], "shopgraph")
    with pytest.raises(ToolError, match="only read queries"):
        admin.query("CREATE (:Customers {name: 'Eve'})")
    with psycopg.connect(served["admin"]) as c:
        assert c.execute("SELECT count(*) FROM shopgraph.\"Customers\"").fetchone()[0] > 0
    assert "Eve" not in names(admin)


@pytest.mark.integration
def test_read_only_transaction_backs_up_the_keyword_check(served, monkeypatch):
    import re

    from governed_ontology import mcp_server
    monkeypatch.setattr(mcp_server, "_WRITE", re.compile(r"(?!)"))  # disable the keyword check
    admin = Tools(served["admin"], "shopgraph")
    with pytest.raises(ToolError, match="read-only"):
        admin.query("CREATE (:Customers {name: 'Eve'})")
    assert "Eve" not in names(admin)


@pytest.mark.integration
def test_rows_are_capped_and_columns_named(served):
    olaf = Tools(served["olaf"], "shopgraph")
    # finance can read orders; customers are row-filtered by region, which olaf has none of
    assert names(olaf) == []
    out = olaf.query("MATCH (o:Orders) RETURN o.id, o.quantity", columns=["order", "quantity"], max_rows=1)
    assert out["truncated"] and set(out["rows"][0]) == {"order", "quantity"}
    vertex = olaf.query("MATCH (o:Orders) RETURN o", max_rows=1)["rows"][0]["result"]
    assert vertex["label"] == "Orders" and "properties" in vertex
    with pytest.raises(ToolError, match="identifiers"):
        olaf.query("MATCH (c) RETURN c", columns=["x; DROP TABLE y"])


@pytest.mark.integration
def test_governance_tools(served):
    nina = Tools(served["nina"], "shopgraph")
    # a reader is neither proposer nor approver: stored specs are not theirs to read
    assert nina.versions() == []
    with pytest.raises(ToolError, match="may read"):
        nina.spec()
    with pytest.raises(ToolError, match="may read"):
        nina.diff(1, 1)
    with pytest.raises(ToolError, match="turned off"):
        nina.propose("graph: shopgraph\nversion: 2\n")

    owner = Tools(served["admin"], "shopgraph", allow_propose=True)
    assert owner.versions()[0]["status"] == "certified"
    assert owner.diff(1, 1) == ["no changes"]
    with pytest.raises(ToolError, match="this server serves"):
        owner.propose(owner.spec().replace("graph: shopgraph", "graph: other"))
    v2 = owner.spec().replace("version: 1", "version: 2", 1)
    assert "must approve" in owner.propose(v2)
    assert [v["status"] for v in owner.versions()] == ["certified", "review"]


@pytest.mark.integration
def test_mcp_server_lists_tools_without_approve(served):
    async def names_of(server):
        return sorted(t.name for t in await server.list_tools())

    assert asyncio.run(names_of(build(served["nina"], "shopgraph"))) == [
        "changes", "definitions", "diff", "labels", "metric", "missing_descriptions", "query",
        "spec", "terms", "timeline", "versions", "whoami"]
    with_propose = asyncio.run(names_of(build(served["admin"], "shopgraph", allow_propose=True)))
    assert "propose" in with_propose and "approve" not in with_propose and "apply" not in with_propose

    async def call():
        server = build(served["nina"], "shopgraph")
        return await server.call_tool("query", {"cypher": "MATCH (c:Customers) RETURN c.name"})
    result = asyncio.run(call())
    assert not getattr(result, "is_error", False)


NO_DATABASE = "postgresql://nobody@127.0.0.1:1/none"  # nothing listens on port 1: refused at once


def test_without_a_database_the_server_starts_and_lists_the_tools_of_every_store():
    async def names_of(server):
        return sorted(t.name for t in await server.list_tools())

    tools = asyncio.run(names_of(build(NO_DATABASE, "shopgraph")))
    assert tools == ["changes", "definitions", "diff", "labels", "metric", "missing_descriptions",
                     "neighbors", "paths", "query", "spec", "sql",
                     "terms", "timeline", "versions", "whoami"]
    assert "propose" not in tools  # still only with --allow-propose
    assert "propose" in asyncio.run(names_of(build(NO_DATABASE, "shopgraph", allow_propose=True)))


def test_without_a_database_a_tool_call_says_what_to_check():
    with pytest.raises(Unreachable, match="cannot connect to the database.*Check ONTOLOGY_DSN"):
        Tools(NO_DATABASE, "shopgraph").labels()
    # still an OperationalError, so the dashboard, the REST API and the CLI handle it as before
    assert issubclass(Unreachable, psycopg.OperationalError)

    async def call():
        return await build(NO_DATABASE, "shopgraph").call_tool("query", {"cypher": "MATCH (n) RETURN n"})
    with pytest.raises(Exception, match="cannot connect to the database"):
        asyncio.run(call())


def test_stdio_without_a_database_lists_tools_and_fails_calls_clearly():
    """What a registry's introspection does: start `governed-ontology mcp` with no reachable database."""
    import shutil
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    exe = shutil.which("governed-ontology") or str(__import__("pathlib").Path(sys.executable).parent / "governed-ontology")
    params = StdioServerParameters(command=exe, args=["mcp", "--graph", "shopgraph"],
                                   env={"ONTOLOGY_DSN": NO_DATABASE})

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            init = await session.initialize()
            tools = sorted(t.name for t in (await session.list_tools()).tools)
            called = await session.call_tool("labels", {})
            return init, tools, called

    init, tools, called = asyncio.run(run())
    assert "did not answer" in (init.instructions or "")
    assert {"query", "sql", "labels", "whoami"} <= set(tools)
    assert called.is_error and "Check ONTOLOGY_DSN" in " ".join(c.text for c in called.content)


@pytest.mark.integration
def test_stdio_end_to_end(served):
    """Start `governed-ontology mcp` as a client would and call it over stdio."""
    import shutil
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    exe = shutil.which("governed-ontology") or str(__import__("pathlib").Path(sys.executable).parent / "governed-ontology")
    params = StdioServerParameters(command=exe, args=["mcp", "--graph", "shopgraph"],
                                   env={"ONTOLOGY_DSN": served["nina"]})

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = sorted(t.name for t in (await session.list_tools()).tools)
            ok = await session.call_tool("query", {"cypher": "MATCH (c:Customers) RETURN c.name",
                                                    "as_of": "2026-01-15"})
            denied = await session.call_tool("query", {"cypher": "MATCH (p:Payments) RETURN p"})
            return tools, ok, denied

    tools, ok, denied = asyncio.run(run())
    assert "query" in tools and "approve" not in tools
    text = " ".join(c.text for c in ok.content)
    assert not ok.is_error and "Ada" in text and "Cyd" in text and "Ada L." not in text
    assert denied.is_error and "permission denied" in " ".join(c.text for c in denied.content)


def check_meaning_follows_grants(served):
    """Apply a v2 with meaning and terms; nina (sales) gets only what her labels allow."""
    with db.connect(served["admin"]) as conn:
        spec = governance.applied_spec(conn, "shopgraph")
        spec.version += 1
        spec.labels["Customers"].meaning = Meaning(description="people who buy", synonyms=["clients"],
                                                   properties={"name": "full name"})
        spec.labels["Payments"].meaning = Meaning(description="money received")
        spec.terms = {
            "order_count": Term("order_count", "Order count", "number of Orders", ["Orders"], expr="count(*)"),
            "paid_orders": Term("paid_orders", "Paid orders", "Orders with a Payments row", ["Orders", "Payments"]),
        }
        spec.validate()
        governance.propose(conn, spec)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE reviewer")
            governance.approve(conn, spec.graph, spec.version)
        apply_spec(conn, spec)
        governance.record_apply(conn, spec)

    nina = Tools(served["nina"], "shopgraph")
    labels = {l["label"]: l for l in nina.labels()}
    assert labels["Customers"]["description"] == "people who buy"
    assert labels["Customers"]["synonyms"] == ["clients"]
    assert labels["Customers"]["property_descriptions"] == {"name": "full name"}
    assert "Payments" not in labels and "description" not in labels["Orders"]
    assert nina.terms() == [{"term": "order_count", "name": "Order count", "definition": "number of Orders",
                             "expr": "count(*)", "labels": ["Orders"]}]
    with db.connect(served["admin"]) as conn:
        conn.execute('REVOKE SELECT ON shopgraph."Orders" FROM sales')
    assert nina.terms() == []
    return nina


@pytest.mark.integration
def test_terms_and_meaning_follow_label_grants(served):
    check_meaning_follows_grants(served)
