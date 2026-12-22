"""The postgres store: the same access, history and audit on PostgreSQL without AGE.

Each test mirrors a property the AGE tests check, written in SQL instead of Cypher.
"""

from datetime import UTC, datetime

import psycopg
import pytest
from test_e2e import BETWEEN, T1, T2, roles

from governed_ontology import audit, backend, db, dialect, governance, introspect, loader, prune, snapshot
from governed_ontology.cli import apply_spec
from governed_ontology.mcp_server import ToolError, Tools
from governed_ontology.spec import RowAcl, Spec, SpecError

pytestmark = pytest.mark.integration

READERS = ["sales", "sales_north", "support", "finance"]


def drafted(conn) -> Spec:
    spec, _ = introspect.draft_spec(introspect.read_tables(conn, "shop"), "shopgraph", "shop")
    spec.labels["Customers"].row_acl = RowAcl(column="region", role="region_{value}")
    spec.approvers = ["ontology_owner"]
    return spec


def sql(conn, role, query, as_of=None, known_at=None):
    with conn.transaction(), db.as_role(conn, role, as_of.isoformat() if as_of else None,
                                        known_at.isoformat() if known_at else None):
        return conn.execute(query).fetchall()


def names(conn, role, as_of=None, graph="shopgraph", known_at=None):
    return sorted(r[0] for r in sql(conn, role, f"SELECT properties->>'name' FROM {graph}.\"Customers\"",
                                    as_of, known_at))


@pytest.fixture
def loaded(plain_database):
    with db.connect(plain_database) as conn:
        roles(conn)
        spec = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        yield conn, spec


def test_without_age_the_graph_goes_to_the_postgres_store(loaded):
    conn, spec = loaded
    assert not dialect.age_installed(conn)
    assert isinstance(backend.for_spec(conn, spec), backend.PostgresBackend)
    assert dialect.POSTGRES.labels(conn, "shopgraph")[:2] == [("Customers", False), ("Orders", False)]
    assert ("ORDERS_CUSTOMER", True) in dialect.POSTGRES.labels(conn, "shopgraph")


def test_render_for_the_postgres_store_needs_no_age():
    spec = Spec.from_dict({"graph": "shopgraph", "version": 1, "store": "postgres", "labels": {
        "Customers": {"kind": "vertex", "source": {"table": "customers", "key": ["id"]}, "readers": ["sales"]}}})
    out = backend.render(spec)
    assert "ag_catalog" not in out and "agtype" not in out
    assert '"shopgraph"."_vertex"' in out and "properties ->> '_acl'" in out


def test_spec_store_is_checked_and_kept_out_of_old_digests():
    base = {"graph": "shopgraph", "version": 1, "labels": {}}
    assert "store" not in Spec.from_dict(base).to_dict()
    assert Spec.from_dict(base | {"store": "postgres"}).to_dict()["store"] == "postgres"
    with pytest.raises(SpecError, match="store must be"):
        Spec.from_dict(base | {"store": "janusgraph"})
    with pytest.raises(SpecError, match="vle_roles applies to Apache AGE only"):
        Spec.from_dict(base | {"store": "postgres", "policy": {"vle_roles": ["graph_admin"]}})


def test_label_and_row_level_access(loaded):
    conn, _ = loaded
    assert names(conn, "sales") == []  # no region role: customers hidden
    assert names(conn, "sales_north") == ["Ada", "Cyd"]  # region_north only
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # no grant on the Orders label
        sql(conn, "support", 'SELECT id FROM shopgraph."Orders"')
    # an edge to a hidden customer is hidden too
    assert sql(conn, "sales", 'SELECT id FROM shopgraph."ORDERS_CUSTOMER"') == []
    assert len(sql(conn, "sales_north", 'SELECT id FROM shopgraph."ORDERS_CUSTOMER"')) == 2


def test_parent_tables_respect_label_grants_and_row_acls(loaded):
    conn, _ = loaded
    got = sql(conn, "support", "SELECT DISTINCT c.relname FROM shopgraph._vertex v JOIN pg_class c ON c.oid = v.tableoid")
    assert {r[0] for r in got} <= {"Customers", "Products", "Reviews"}
    # sales reads Customers but no region: the parent hides them as the label does
    got = sql(conn, "sales", "SELECT c.relname FROM shopgraph._vertex v JOIN pg_class c ON c.oid = v.tableoid")
    assert "Customers" not in {r[0] for r in got}
    # no edge through the parent ends at a vertex the role cannot see
    visible = {r[0] for r in sql(conn, "sales_north", "SELECT id FROM shopgraph._vertex")}
    for s, e in sql(conn, "sales_north", "SELECT start_id, end_id FROM shopgraph._edge"):
        assert s in visible and e in visible


def test_a_role_with_no_grant_sees_nothing(loaded):
    conn, spec = loaded
    results = audit.run_without_grants(conn, spec)
    assert results and all(r.ok for r in results), [str(r) for r in results if not r.ok]
    assert all(r.denied or not r.leaked for r in results)


def test_audit_finds_no_leak_and_has_no_graph_stats_probe(loaded):
    conn, spec = loaded
    results = audit.run(conn, spec, READERS, T2)
    assert all(r.ok for r in results), [str(r) for r in results if not r.ok]
    assert not any(r.probe == "graph_stats" for r in results)
    walk = [r for r in results if r.role == "sales_north" and r.probe == "var_length"]
    assert walk and not walk[0].denied and not walk[0].missing  # recursive SQL runs under row security
    assert audit.grant_drift(conn, spec) == []


def test_audit_catches_a_missing_parent_policy(loaded):
    conn, spec = loaded
    conn.execute("ALTER TABLE shopgraph._vertex DISABLE ROW LEVEL SECURITY")
    leaks = [r for r in audit.run(conn, spec, ["support"], T2) if not r.ok]
    assert any(r.probe == "any_vertex" for r in leaks)


def test_grant_drift_reports_a_hand_made_grant_and_apply_revokes_it(loaded):
    conn, spec = loaded
    conn.execute('GRANT SELECT ON shopgraph."Payments" TO support')
    assert audit.grant_drift(conn, spec) == ["label Payments: SELECT granted to ['support'], not readers in the spec"]
    apply_spec(conn, spec)
    assert audit.grant_drift(conn, spec) == []


def test_nobody_else_can_add_a_table_under_the_parents(loaded):
    conn, _ = loaded
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with conn.transaction(), db.as_role(conn, "sales"):
            conn.execute("CREATE TABLE shopgraph.sneak () INHERITS (shopgraph._vertex)")


def test_point_in_time_and_known_at(loaded):
    conn, spec = loaded
    conn.execute("UPDATE shop.customers SET name = 'Ada L.' WHERE id = 1")
    loader.load(conn, conn, spec, T2)
    assert names(conn, "sales_north") == ["Ada L.", "Cyd"]
    assert names(conn, "sales_north", BETWEEN) == ["Ada", "Cyd"]
    # before the second load ran, the graph did not know the new name yet
    assert names(conn, "sales_north", known_at=datetime(2000, 1, 1, tzinfo=UTC)) == []


def test_label_removed_from_the_spec_is_retired(loaded):
    conn, spec = loaded
    assert sql(conn, "finance", 'SELECT id FROM shopgraph."PAYMENTS_ORDER"')
    del spec.labels["PAYMENTS_ORDER"]
    apply_spec(conn, spec)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # every grant on it is revoked
        sql(conn, "finance", 'SELECT id FROM shopgraph."PAYMENTS_ORDER"')
    assert ("PAYMENTS_ORDER", True) in dialect.POSTGRES.labels(conn, "shopgraph")  # its rows stay for history
    stats = loader.load(conn, conn, spec, T2)
    assert stats.retired.get("PAYMENTS_ORDER")


def test_a_renamed_label_keeps_its_rows(loaded):
    conn, spec = loaded
    before = len(sql(conn, "sales", 'SELECT id FROM shopgraph."Products"'))
    label = spec.labels.pop("Products")
    label.name, label.renamed_from = "Goods", "Products"
    spec.labels["Goods"] = label
    for e in spec.edges():
        if e.to_label == "Products":
            e.to_label = "Goods"
    apply_spec(conn, spec)
    assert len(sql(conn, "sales", 'SELECT id FROM shopgraph."Goods"')) == before
    assert ("Products", False) not in dialect.POSTGRES.labels(conn, "shopgraph")


def test_snapshot_and_prune(loaded):
    conn, spec = loaded
    conn.execute("UPDATE shop.customers SET name = 'Ada L.' WHERE id = 1")
    loader.load(conn, conn, spec, T2)
    snapshot.snapshot(conn, spec, BETWEEN, "shopthen")
    assert dialect.POSTGRES.graph_exists(conn, "shopthen")
    assert names(conn, "sales_north", graph="shopthen") == ["Ada", "Cyd"]
    with pytest.raises(ValueError, match="already exists"):
        snapshot.snapshot(conn, spec, BETWEEN, "shopthen")
    counts = prune.prune(conn, "shopgraph", datetime(2026, 3, 1, tzinfo=UTC), apply=True)
    assert counts.get("Customers") == 1
    assert names(conn, "sales_north", BETWEEN) == ["Cyd"]  # Ada's January version is gone


def test_postgres_store_in_a_database_that_has_age(database):
    """store: postgres keeps a graph in plain tables even where AGE is installed."""
    with db.connect(database) as conn:
        roles(conn)
        spec = drafted(conn)
        spec.store = "postgres"
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        assert dialect.detect(conn, "shopgraph") is dialect.POSTGRES
        assert names(conn, "sales_north") == ["Ada", "Cyd"]
        with pytest.raises(ValueError, match="already exists in the postgres store"):
            dialect.detect(conn, "shopgraph", "age")
        assert all(r.ok for r in audit.run(conn, spec, READERS))


# ---- the tools an agent uses ------------------------------------------------

@pytest.fixture
def served(plain_database):
    with db.connect(plain_database) as conn:
        roles(conn)
        spec = drafted(conn)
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
              CREATE ROLE nina LOGIN PASSWORD 'nina' IN ROLE sales, region_north; END IF; END $$""")
    host = plain_database.split("@", 1)[1]
    return {"nina": f"postgresql://nina:nina@{host}", "admin": plain_database}


def tool_names(t: Tools, as_of=None):
    rows = t.sql('SELECT properties->>\'name\' AS name FROM "Customers"', as_of=as_of)["rows"]
    return sorted(r["name"] for r in rows)


def test_sql_tool_reads_as_the_login(served):
    nina = Tools(served["nina"], "shopgraph")
    assert nina.store() == "postgres"
    assert tool_names(nina) == ["Ada L.", "Cyd"]
    assert tool_names(nina, as_of=BETWEEN.isoformat()) == ["Ada", "Cyd"]
    readable = {l["label"] for l in nina.labels()}
    assert "Customers" in readable and "Payments" not in readable
    with pytest.raises(ToolError, match="permission denied"):
        nina.sql('SELECT * FROM "Payments"')
    # % is not a placeholder: the statement is sent as written
    rows = nina.sql("SELECT properties->>'name' AS n FROM \"Customers\" WHERE properties->>'name' LIKE 'A%'")["rows"]
    assert [r["n"] for r in rows] == ["Ada L."]


@pytest.mark.parametrize("bad, why", [
    ('DELETE FROM "Customers"', "only read queries"),
    ("SELECT 1; DELETE FROM \"Customers\"", "one statement only"),
    ("SELECT 1; COMMIT", "one statement only"),
    ("WITH d AS (DELETE FROM \"Customers\" RETURNING id) SELECT * FROM d", "read-only|data-modifying"),
    ('SELECT id FROM "Customers" FOR UPDATE', "read-only"),
])
def test_sql_tool_refuses_writes_and_second_statements(served, bad, why):
    nina = Tools(served["nina"], "shopgraph")
    with pytest.raises(ToolError, match=why):
        nina.sql(bad)


def test_strings_and_comments_do_not_trip_the_statement_check(served):
    nina = Tools(served["nina"], "shopgraph")
    rows = nina.sql("SELECT 'a;b' AS x -- ; DELETE\n")["rows"]
    assert rows == [{"x": "a;b"}]


def test_cypher_query_on_a_postgres_graph_says_to_use_sql(served):
    with pytest.raises(ToolError, match="no Cypher"):
        Tools(served["nina"], "shopgraph").query("MATCH (n) RETURN n")


def test_neighbors_and_paths_only_walk_visible_edges(served):
    admin, nina = Tools(served["admin"], "shopgraph"), Tools(served["nina"], "shopgraph")
    ada = nina.sql("SELECT id FROM \"Customers\" WHERE properties->>'name' = 'Ada L.'")["rows"][0]["id"]
    near = nina.neighbors(ada)
    assert near and all(n["edge"]["label"] == "ORDERS_CUSTOMER" and n["vertex"]["label"] == "Orders" for n in near)
    order = near[0]["vertex"]["id"]
    # Order -> Customer and Order -> Product: both visible to sales_north
    out = nina.paths(order, max_hops=2)
    ends = {p["vertices"][-1] for p in out["paths"]}
    labels = {v["id"]: v["label"] for v in out["vertices"]}
    assert ada in ends and {labels[e] for e in ends} == {"Customers", "Products"}
    # a customer of another region is not reachable for nina, though the admin walks to it
    brook = admin.sql("SELECT id FROM \"Customers\" WHERE properties->>'name' = 'Brook'")["rows"][0]["id"]
    other = admin.neighbors(brook)[0]["vertex"]["id"]
    assert nina.paths(other, end_id=brook)["paths"] == []
    assert admin.paths(other, end_id=brook)["paths"]
    with pytest.raises(ToolError, match="max_hops"):
        nina.paths(order, max_hops=9)


def test_cli_walkthrough_without_age(plain_database, tmp_path):
    """The README walkthrough on PostgreSQL with no extension: nothing to choose, the store follows."""
    import yaml
    from click.testing import CliRunner
    from test_cli import as_role

    from governed_ontology.cli import main

    def run(*args, ok=True):
        result = CliRunner().invoke(main, list(args), catch_exceptions=False)
        if ok:
            assert result.exit_code == 0, result.output
        return result

    dsn = plain_database
    with psycopg.connect(dsn, autocommit=True) as c:
        roles(c)
    spec_file = tmp_path / "ontology.yaml"
    run("init", "--source", dsn, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(spec_file))
    d = yaml.safe_load(spec_file.read_text(encoding="utf-8"))
    d["labels"]["Customers"]["row_acl"] = {"column": "region", "role": "region_{value}"}
    d["governance"]["approvers"] = ["ontology_owner"]
    spec_file.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    assert "ag_catalog" not in run("policy", "render", "--store", "postgres", str(spec_file)).output

    run("ontology", "install", "--dsn", dsn)
    run("ontology", "propose", "--dsn", dsn, str(spec_file))
    run("ontology", "approve", "--dsn", as_role(dsn, "reviewer"), "--graph", "shopgraph", "--version", "1")
    assert "indexes created" in run("apply", "--dsn", dsn, "--graph", "shopgraph").output
    assert "Customers=3" in run("load", "--dsn", dsn, "--source", dsn, "--graph", "shopgraph",
                                "--as-of", "2026-01-01").output
    report = run("audit", "--dsn", dsn, "--graph", "shopgraph", "--role", "sales_north", "--role", "support")
    assert "0 leaking probe(s)" in report.output and "0 grant drift(s)" in report.output
    run("snapshot", "--dsn", dsn, "--graph", "shopgraph", "--as-of", "2026-01-15", "--target", "shop_jan")
    assert "would prune 0" in run("prune", "--dsn", dsn, "--graph", "shopgraph", "--before", "2026-01-01").output
    with psycopg.connect(dsn) as c:
        assert dialect.POSTGRES.graph_exists(c, "shopgraph") and dialect.POSTGRES.graph_exists(c, "shop_jan")


def test_mcp_offers_sql_tools_for_a_postgres_graph(served):
    import asyncio

    from governed_ontology.mcp_server import build

    async def names_of(server):
        return sorted(t.name for t in await server.list_tools())
    assert asyncio.run(names_of(build(served["nina"], "shopgraph"))) == [
        "changes", "definitions", "diff", "labels", "metric", "missing_descriptions", "neighbors", "paths", "spec", "sql",
        "terms", "timeline", "versions", "whoami"]


def test_rest_api_serves_sql_neighbors_and_paths(served):
    from test_api import TOKEN, _start

    server, call = _start(served["nina"], token=TOKEN)
    try:
        status, body = call("/v1/sql", {"sql": "SELECT id, properties->>'name' AS name FROM \"Customers\""},
                            token=TOKEN)
        assert status == 200 and sorted(r["name"] for r in body["rows"]) == ["Ada L.", "Cyd"]
        ada = next(r["id"] for r in body["rows"] if r["name"] == "Ada L.")
        status, near = call("/v1/neighbors", {"vertex_id": ada}, token=TOKEN)
        assert status == 200 and near and near[0]["vertex"]["label"] == "Orders"
        status, walk = call("/v1/paths", {"start_id": near[0]["vertex"]["id"], "max_hops": 1}, token=TOKEN)
        assert status == 200 and walk["paths"]
        assert call("/v1/sql", {"sql": 'SELECT * FROM "Payments"'}, token=TOKEN)[0] == 403
        assert call("/v1/sql", {"sql": "SELECT 1", "role": "finance"}, token=TOKEN)[0] == 400  # never a role
        assert "/v1/sql" in call("/openapi.json", token=TOKEN)[1]["paths"]
    finally:
        server.shutdown()


def test_reader_joins_use_the_id_indexes_without_a_superuser_step(plain_database):
    """bigint equality is LEAKPROOF already, so the endpoint lookups under the policy use the
    id indexes with no ALTER FUNCTION, which on AGE needs a superuser."""
    with db.connect(plain_database) as conn:
        roles(conn)
        spec = drafted(conn)
        apply_spec(conn, spec, indexes=True)
        loader.load(conn, conn, spec, T1)
        with conn.transaction(), db.as_role(conn, "sales_north"):
            conn.execute("SET LOCAL enable_seqscan = off")
            plan = "\n".join(r[0] for r in conn.execute(
                'EXPLAIN SELECT e.id FROM shopgraph."ORDERS_CUSTOMER" e '
                'JOIN shopgraph."Customers" c ON c.id = e.end_id'))
        assert "Index Cond: (id = " in plan or "Index Cond: (end_id = " in plan or "Index Cond: (start_id = " in plan, plan


def test_terms_and_meaning_follow_label_grants_without_age(served):
    from test_mcp import check_meaning_follows_grants
    check_meaning_follows_grants(served)


def test_sql_tool_stops_reading_at_max_rows(served):
    """Rows past max_rows + 1 stay on the server: a huge result costs the client almost nothing."""
    import resource
    import time
    nina = Tools(served["nina"], "shopgraph")
    five = nina.sql("SELECT g FROM generate_series(1, 5) g", max_rows=5)
    assert [r["g"] for r in five["rows"]] == [1, 2, 3, 4, 5] and five["truncated"] is False
    six = nina.sql("SELECT g FROM generate_series(1, 6) g", max_rows=5)
    assert len(six["rows"]) == 5 and six["truncated"] is True
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.monotonic()
    big = nina.sql("SELECT g, repeat('x', 200) AS pad FROM generate_series(1, 3000000) g", max_rows=3)
    took = time.monotonic() - t0
    grown = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before  # KiB on Linux
    assert len(big["rows"]) == 3 and big["truncated"] is True
    assert grown < 50_000 and took < 5, (grown, took)  # buffered, it would be ~600 MB
    assert nina.sql("SELECT 1 AS one")["rows"] == [{"one": 1}]  # the cursor did not outlive its call
def _dense(conn, schema: str, n: int, branching: int) -> None:
    """A graph-shaped schema with n vertices, each with `branching` out-edges, for the path search alone."""
    conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    conn.execute(f"CREATE SCHEMA {schema}")
    conn.execute(f"CREATE TABLE {schema}._vertex (id bigint PRIMARY KEY, properties jsonb DEFAULT '{{}}')")
    conn.execute(f"CREATE TABLE {schema}._edge (id bigint PRIMARY KEY, start_id bigint, end_id bigint, "
                 "properties jsonb DEFAULT '{}')")
    conn.execute(f"CREATE INDEX ON {schema}._edge (start_id)")
    conn.execute(f"INSERT INTO {schema}._vertex (id) SELECT g FROM generate_series(1, {n}) g")
    conn.execute(f"INSERT INTO {schema}._edge (id, start_id, end_id) "
                 f"SELECT v * {branching} + k, v, (v * 7919 + k * 104729) % {n} + 1 "
                 f"FROM generate_series(1, {n}) v, generate_series(0, {branching - 1}) k")
    conn.execute(f"ANALYZE {schema}._edge")


@pytest.mark.parametrize("branching", [5, 20])
def test_path_search_stops_at_its_budget_and_says_so(plain_database, branching):
    import time

    from governed_ontology.backend import PostgresBackend
    with db.connect(plain_database) as conn:
        _dense(conn, "densegraph", 5000, branching)
        b = PostgresBackend(conn)
        timings = {}
        for hops in (1, 2, 3, 4):
            t0 = time.monotonic()
            got = b.paths(1, graph="densegraph", end_id=999_999, max_hops=hops, limit=10, max_expanded=20_000)
            timings[hops] = round(time.monotonic() - t0, 3)
            assert got["paths"] == []
            assert got["incomplete"] is (branching ** hops >= 20_000), (hops, got["expanded"])
            assert got["expanded"] <= 20_001
        print(f"branching {branching}, absent destination, seconds by max_hops: {timings}")
        assert max(timings.values()) < 3


def test_path_search_on_a_small_graph_is_complete_and_ordered_by_edges(plain_database):
    from governed_ontology.backend import PostgresBackend
    with db.connect(plain_database) as conn:
        _dense(conn, "smallgraph", 4, 1)
        conn.execute("INSERT INTO smallgraph._edge (id, start_id, end_id) VALUES (100, 1, 2), (101, 1, 2)")
        got = PostgresBackend(conn).paths(1, graph="smallgraph", end_id=2, max_hops=1)
        assert got["incomplete"] is False
        assert [p["edges"] for p in got["paths"]] == sorted(p["edges"] for p in got["paths"])  # parallel edges
        assert len(got["paths"]) == len({tuple(p["edges"]) for p in got["paths"]}) >= 2
