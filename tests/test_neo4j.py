"""The neo4j store: governance in PostgreSQL, the graph in Neo4j, access by Neo4j Enterprise privileges.

Unit tests check the privileges written for a spec. Community tests run in CI: loading, history,
queries, and that apply refuses an edition without privileges. Enterprise tests run only when
GOVERNED_ONTOLOGY_NEO4J_EE_IMAGE and GOVERNED_ONTOLOGY_NEO4J_LICENSE are set (see conftest).
"""

from datetime import UTC, datetime, timedelta

import pytest
from click.testing import CliRunner
from conftest import NEO4J_PASSWORD
from test_e2e import T1, T2, roles

from governed_ontology import backend, changes, db, governance, instants, introspect, neo4j_backend, prune
from governed_ontology.cli import main
from governed_ontology.mcp_server import ToolError, Tools
from governed_ontology.spec import RowAcl, Spec, SpecError

T3 = datetime(2026, 3, 1, tzinfo=UTC)
T4 = datetime(2026, 4, 1, tzinfo=UTC)
READERS = ["sales", "sales_north", "support", "finance"]


def drafted(conn) -> Spec:
    spec, _ = introspect.draft_spec(introspect.read_tables(conn, "shop"), "shopgraph", "shop")
    spec.labels["Customers"].row_acl = RowAcl(column="region", role="region_{value}")
    spec.approvers = ["ontology_owner"]
    spec.store = "neo4j"
    return spec


def small_spec(**extra) -> Spec:
    labels = {
        "Customers": {"kind": "vertex", "source": {"table": "customers", "key": ["id"]}, "properties": ["id", "region"],
                      "readers": ["sales", "support"], "row_acl": {"column": "region", "role": "region_{value}"}},
        "Notes": {"kind": "vertex", "source": {"table": "notes", "key": ["id"]}, "readers": ["support"],
                  "row_acl": {"column": "team", "role": "{value}", "if_missing": "readers"}},
        "Orders": {"kind": "vertex", "source": {"table": "orders", "key": ["id"]}, "readers": ["sales"]},
        "ORDERS_CUSTOMER": {"kind": "edge", "source": {"table": "orders", "from": "Orders", "to": "Customers",
                                                       "from_columns": ["id"], "to_columns": ["customer_id"]},
                            "readers": ["sales"]},
    }
    return Spec.from_dict({"graph": "shopgraph", "version": 1, "store": "neo4j", "labels": labels} | extra)


# ---------------------------------------------------------------- unit


def test_spec_store_neo4j_is_checked():
    assert small_spec().store == "neo4j"
    with pytest.raises(SpecError, match="vle_roles applies to Apache AGE only"):
        small_spec(policy={"vle_roles": ["graph_admin"]})
    bad = small_spec().to_dict()
    bad["labels"]["_Hidden"] = bad["labels"].pop("Orders")
    with pytest.raises(SpecError, match="reserved in the neo4j store"):
        Spec.from_dict(bad)
    bad = small_spec().to_dict()
    bad["labels"]["ORDERS_CUSTOMER"]["row_acl"] = {"column": "region", "role": "r_{value}"}
    with pytest.raises(SpecError, match="row ACL on an edge"):
        Spec.from_dict(bad)
    for graph in ("shop__archive", "shop_"):
        # shop_ with role sales and shop with role _sales would share go_shop___sales
        with pytest.raises(SpecError, match="may not contain __ or end in _"):
            Spec.from_dict(small_spec().to_dict() | {"graph": graph})
    renamed = small_spec().to_dict()
    renamed["labels"]["Orders"]["renamed_from"] = "Purchases"
    assert Spec.from_dict(renamed).labels["Orders"].renamed_from == "Purchases"  # apply records it first
    bad = small_spec().to_dict()
    bad["labels"]["Customers"]["properties"].append("_json")
    with pytest.raises(SpecError, match="_json is reserved"):
        Spec.from_dict(bad)


def test_privileges_are_grants_only_with_membership_resolved():
    spec = small_spec()
    sales = neo4j_backend.compile_role(spec, "neo4j", "sales_north", {"sales_north", "sales"},
                                       {"sales_north", "sales", "region_north"})
    assert sales == [
        "GRANT ACCESS ON DATABASE `neo4j` TO `go_shopgraph__sales_north`",
        "GRANT MATCH {*} ON GRAPH `neo4j` FOR (n:`Customers`) WHERE n._acl IN "
        "['region_north', 'sales', 'sales_north'] TO `go_shopgraph__sales_north`",
        # a row without _acl is open to the label's readers, as the row policies read it
        "GRANT MATCH {*} ON GRAPH `neo4j` FOR (n:`Customers`) WHERE n._acl IS NULL TO `go_shopgraph__sales_north`",
        "GRANT MATCH {*} ON GRAPH `neo4j` NODES `Orders` TO `go_shopgraph__sales_north`",
        "GRANT MATCH {*} ON GRAPH `neo4j` RELATIONSHIPS `ORDERS_CUSTOMER` TO `go_shopgraph__sales_north`",
    ]
    support = neo4j_backend.compile_role(spec, "neo4j", "support", {"support"}, {"support"})
    assert "GRANT MATCH {*} ON GRAPH `neo4j` FOR (n:`Notes`) WHERE n._acl IS NULL TO `go_shopgraph__support`" in support
    assert not any("Orders" in c for c in support)
    # a role that inherits no reader reads nothing but may enter the database
    assert neo4j_backend.compile_role(spec, "neo4j", "nobody", {"nobody"}, {"nobody"}) == [
        "GRANT ACCESS ON DATABASE `neo4j` TO `go_shopgraph__nobody`"]
    text = backend.render(spec)
    assert "DENY" not in text and "CREATE ROLE `go_shopgraph__sales`;" in text


def test_privilege_spelling_matches_show_privileges():
    ours = "GRANT MATCH {*} ON GRAPH `neo4j` FOR (n:`Customers`) WHERE n._acl IN ['a', 'b'] TO `go_g__sales`"
    shown = "GRANT MATCH {*} ON GRAPH `neo4j` FOR (n:Customers) WHERE n._acl IN ['a', 'b'] TO `go_g__sales`"
    assert neo4j_backend._norm(ours) == neo4j_backend._norm(shown)
    # Neo4j keeps a one-element IN as =
    assert neo4j_backend._norm("GRANT MATCH {*} ON GRAPH `n` FOR (n:`C`) WHERE n._acl IN ['f'] TO `r`") == \
        neo4j_backend._norm("GRANT MATCH {*} ON GRAPH `n` FOR (n:C) WHERE n._acl = 'f' TO `r`")
    assert neo4j_backend._norm("GRANT MATCH {*} ON GRAPH `neo4j` NODES `Orders` TO `r`") == \
        neo4j_backend._norm("GRANT MATCH {*} ON GRAPH `neo4j` NODE Orders TO `r`")


def test_properties_neo4j_cannot_hold_round_trip_as_json():
    props = {"a": 1, "tags": ["x", "y"], "doc": {"k": [1, {"z": None}]}, "mixed": [1, "a"]}
    stored = neo4j_backend._encode(props)
    assert stored["tags"] == ["x", "y"] and isinstance(stored["doc"], str) and stored["_json"] == ["doc", "mixed"]
    assert neo4j_backend._decode(stored) == props


def test_backend_lookup_knows_neo4j(monkeypatch):
    monkeypatch.delenv(neo4j_backend.ENV_URI, raising=False)
    assert not neo4j_backend.configured()
    with pytest.raises(backend.BackendError, match=neo4j_backend.ENV_URI):
        neo4j_backend.Neo4jBackend(object()).driver  # noqa: B018


# ---------------------------------------------------------------- Community (CI)


def _wipe(uri: str) -> None:
    import neo4j
    with neo4j.GraphDatabase.driver(uri, auth=("neo4j", NEO4J_PASSWORD)) as d:
        d.execute_query("MATCH (n) DETACH DELETE n")
        if d.execute_query("CALL dbms.components() YIELD edition RETURN edition").records[0][0] == "enterprise":
            for r in d.execute_query("SHOW DATABASES YIELD name RETURN DISTINCT name", database_="system").records:
                if r[0].startswith("go-at.") or r[0] == "shopjan":  # time slices and the snapshot test's copy
                    d.execute_query(f"DROP DATABASE `{r[0]}` IF EXISTS WAIT", database_="system")
            for r in d.execute_query("SHOW USERS YIELD user RETURN user", database_="system").records:
                if r[0].startswith("go_"):
                    d.execute_query(f"DROP USER `{r[0]}`", database_="system")
            for r in d.execute_query("SHOW ROLES YIELD role RETURN role", database_="system").records:
                if r[0].startswith("go_"):
                    d.execute_query(f"DROP ROLE `{r[0]}`", database_="system")
            for r in d.execute_query("SHOW INDEXES YIELD name, owningConstraint "
                                     "WHERE owningConstraint IS NULL RETURN name").records:
                if r[0].startswith("go_"):
                    d.execute_query(f"DROP INDEX `{r[0]}`")


def _use(monkeypatch, uri: str) -> None:
    monkeypatch.setenv(neo4j_backend.ENV_URI, uri)
    monkeypatch.setenv(neo4j_backend.ENV_USER, "neo4j")
    monkeypatch.setenv(neo4j_backend.ENV_PASSWORD, NEO4J_PASSWORD)
    monkeypatch.delenv(neo4j_backend.ENV_DATABASE, raising=False)
    _wipe(uri)


@pytest.fixture
def community(plain_database, neo4j_server, monkeypatch):
    _use(monkeypatch, neo4j_server)
    with db.connect(plain_database) as conn:
        roles(conn)
        yield plain_database, conn, drafted(conn)
    _wipe(neo4j_server)


def _names(b, cypher, role=None):
    import json
    return sorted((json.loads(r[0]) for r in b.query(cypher, ["x"], graph="shopgraph", role=role)), key=json.dumps)


@pytest.mark.integration
def test_community_refuses_apply(community):
    _, conn, spec = community
    b = backend.for_spec(conn, spec)
    assert isinstance(b, neo4j_backend.Neo4jBackend) and b.edition() == "community"
    with pytest.raises(backend.BackendError, match="Community Edition has no roles"):
        b.apply(spec)


@pytest.mark.integration
def test_community_load_keeps_history_out_of_the_current_graph(community):
    _, conn, spec = community
    b = backend.for_spec(conn, spec)
    stats = b.load(conn, spec, T1)
    assert stats.created["Customers"] == 3 and stats.created["ORDERS_CUSTOMER"] == 3
    assert _names(b, "MATCH (c:Customers) RETURN c.name") == ["Ada", "Brook", "Cyd"]

    conn.execute("UPDATE shop.customers SET email = 'ada@new.example' WHERE id = 1")
    stats = b.load(conn, spec, T2)
    assert stats.closed["Customers"] == 1 and stats.created["Customers"] == 1
    # the old version moved to a label no reader is granted; its edge was re-created as a closed type
    assert _names(b, "MATCH (c:Customers__closed) RETURN c.email") == ["ada@example.com"]
    assert _names(b, "MATCH (c:Customers) RETURN c.name") == ["Ada", "Brook", "Cyd"]
    assert _names(b, "MATCH (:Orders {id: 100})-[:ORDERS_CUSTOMER]->(c) RETURN c.email") == ["ada@new.example"]
    assert _names(b, "MATCH ()-[e:ORDERS_CUSTOMER__closed]->() RETURN e._valid_to") == [T2.isoformat()]

    conn.execute("DELETE FROM shop.reviews WHERE id = 4")
    stats = b.load(conn, spec, T3)
    assert stats.closed == {"Reviews": 1}
    assert not stats.created.get("Customers")
    assert b.labels_with_rows("shopgraph", ["Customers", "Reviews", "Nothing"]) == {"Customers", "Reviews"}
    assert ("Customers", False) in b.readable_labels("shopgraph")  # as the superuser: every label
    rows = conn.execute("SELECT stats FROM governed_ontology.load_log WHERE graph = 'shopgraph'").fetchall()
    assert len(rows) == 3  # the load log stays in PostgreSQL


@pytest.mark.integration
def test_community_queries_are_read_only_and_current(community):
    dsn, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    with pytest.raises(backend.QueryError, match="as_of and known_at"):
        b.query("MATCH (n) RETURN n", ["n"], graph="shopgraph", as_of="2026-01-01")
    with pytest.raises(backend.QueryError):
        b.query("CREATE (x:Customers) RETURN x", ["x"], graph="shopgraph")
    with pytest.raises(backend.QueryError, match="columns"):
        b.query("MATCH (n) RETURN n, n", ["n"], graph="shopgraph")
    with pytest.raises(backend.BackendError):
        b.query("MATCH (n) RETURN count(n)", ["n"], graph="shopgraph", role="sales")  # no impersonation
    # no store in the spec: found in Neo4j because PostgreSQL has no such graph
    assert isinstance(backend.for_connection(conn, "shopgraph"), neo4j_backend.Neo4jBackend)
    t = Tools(dsn, "shopgraph")
    assert t.store() == "neo4j"
    out = t.query("MATCH (o:Orders)-[e:ORDERS_CUSTOMER]->(c:Customers) RETURN o.id, c, e ORDER BY o.id",
                  ["id", "c", "e"])
    first = out["rows"][0]
    assert first["id"] == 100 and first["c"]["label"] == "Customers" and first["c"]["properties"]["name"] == "Ada"
    assert first["e"]["label"] == "ORDERS_CUSTOMER" and first["e"]["end_id"] == first["c"]["id"]
    with pytest.raises(ToolError, match="as_of"):
        t.query("MATCH (n) RETURN n", as_of="2026-01-01")


@pytest.mark.integration
def test_a_role_switch_is_authorized_by_postgresql(community):
    dsn, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    conn.execute("""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'go_viewer') THEN
                      CREATE ROLE go_viewer LOGIN NOINHERIT PASSWORD 'viewer'; END IF; END $$""")
    conn.execute("GRANT sales_north TO go_viewer")
    viewer = "postgresql://go_viewer:viewer@" + dsn.split("@", 1)[1]
    with db.connect(viewer) as vc:
        vb = neo4j_backend.Neo4jBackend(vc)
        # a superuser role it cannot become must not open the Neo4j login itself
        with pytest.raises(backend.PermissionDenied, match="cannot act as role postgres"):
            vb.query("MATCH (n) RETURN count(n)", ["n"], graph="shopgraph", role="postgres")
        with pytest.raises(backend.PermissionDenied, match="cannot act as role finance"):
            vb.count("Payments", False, graph="shopgraph", role="finance")
        assert vc.execute("SELECT current_user").fetchone()[0] == "go_viewer"  # the check left no role behind


@pytest.mark.integration
def test_a_graph_keeps_its_store_and_its_spec_names_it(community):
    _, conn, spec = community
    backend.for_spec(conn, spec).load(conn, spec, T1)
    elsewhere = Spec.from_dict(spec.to_dict() | {"store": "postgres"})
    with pytest.raises(ValueError, match="already exists in the neo4j store, not postgres"):
        backend.for_spec(conn, elsewhere)
    unnamed = spec.to_dict()
    del unnamed["store"]
    unnamed = Spec.from_dict(unnamed)
    b = backend.for_spec(conn, unnamed)
    assert isinstance(b, neo4j_backend.Neo4jBackend)
    with pytest.raises(backend.BackendError, match="must say store: neo4j"):
        b.load(conn, unnamed, T2)


@pytest.mark.integration
def test_the_load_clock_survives_a_lost_load_log_row(community):
    _, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    b.load(conn, spec, T3)
    # as if PostgreSQL had failed after Neo4j committed the T3 load
    conn.execute("DELETE FROM governed_ontology.load_log WHERE as_of = %s", (T3,))
    # the next load first writes the lost T3 row back from Neo4j, so going back to T2 is refused
    with pytest.raises(ValueError, match="must be later than the last load 2026-03-01"):
        b.load(conn, spec, T2)
    assert "go_marker_slot" in {r["name"] for r in b._run("SHOW CONSTRAINTS YIELD name RETURN name")}
    row = conn.execute("SELECT ontology_version, stats FROM governed_ontology.load_log "
                       "WHERE graph = 'shopgraph' AND as_of = %s", (T3,)).fetchone()
    assert row is not None and row[0] is None and "recovered" in row[1]
    from governed_ontology import status
    assert any("recorded afterwards" in n for n in status.check(conn, "shopgraph").notes)
    b.load(conn, spec, T4)
    assert conn.execute("SELECT count(*) FROM governed_ontology.load_log WHERE graph = 'shopgraph'").fetchone()[0] == 3
    # Neo4j's own guard, for a load that skips the recovery
    with pytest.raises(ValueError, match="recorded in Neo4j"):
        with b.driver.session(database=b.database) as s, s.begin_transaction() as tx:
            b._claim(tx, "shopgraph", T3)


@pytest.mark.integration
def test_metadata_follows_neo4j_readers(community):
    import json
    _, conn, spec = community
    from governed_ontology import governance
    governance.install(conn)
    s = json.dumps(spec.to_dict())
    reads = lambda label, who: conn.execute(  # noqa: E731
        "SELECT governed_ontology.reads_label('shopgraph', %s::jsonb, %s, %s)", (s, label, who)).fetchone()[0]
    assert reads("Customers", "sales_north") and reads("Payments", "finance")
    assert not reads("Payments", "sales_north") and not reads("Nothing", "sales_north")


@pytest.mark.integration
def test_one_graph_per_neo4j_database(community):
    _, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    other = Spec.from_dict(spec.to_dict() | {"graph": "othergraph"})
    with pytest.raises(ValueError, match="already holds graph shopgraph"):
        backend.for_spec(conn, other).load(conn, other, T1)


@pytest.mark.integration
def test_two_first_claims_for_different_graphs_cannot_both_win(community):
    import threading

    from neo4j.exceptions import ConstraintError
    _, conn, spec = community
    first = backend.for_spec(conn, spec)
    second = backend.for_spec(conn, Spec.from_dict(spec.to_dict() | {"graph": "othergraph"}))
    first._marker_constraint()
    lost: list[Exception] = []

    def claim_other() -> None:
        try:
            with second.driver.session(database=second.database) as s, s.begin_transaction() as tx:
                second._claim(tx, "othergraph")
                tx.commit()
        except (ValueError, ConstraintError) as e:
            lost.append(e)

    with first.driver.session(database=first.database) as s:
        tx = s.begin_transaction()
        first._claim(tx, "shopgraph")  # not committed yet: the other claim runs meanwhile
        t = threading.Thread(target=claim_other)
        t.start()
        t.join(2)
        tx.commit()
        t.join(60)
    assert not t.is_alive() and len(lost) == 1
    markers = first.driver.execute_query("MATCH (m:_GovernedOntology) RETURN m.graph AS g",
                                         database_=first.database).records
    assert [r["g"] for r in markers] == ["shopgraph"]


@pytest.mark.integration
def test_community_prune_deletes_closed_versions_and_their_edges(community):
    dsn, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    conn.execute("UPDATE shop.customers SET email = 'ada@new.example' WHERE id = 1")
    b.load(conn, spec, T2)
    runner = CliRunner()
    dry = runner.invoke(main, ["prune", "--dsn", dsn, "--graph", "shopgraph", "--before", "2026-03-01"])
    assert dry.exit_code == 0, dry.output
    assert "would prune" in dry.output and "Customers 1" in dry.output
    assert _names(b, "MATCH (c:Customers__closed) RETURN c.email") == ["ada@example.com"]  # only counted
    early = runner.invoke(main, ["prune", "--dsn", dsn, "--graph", "shopgraph", "--before", "2026-01-15", "--yes"])
    assert early.exit_code == 0 and "pruned 0 versions" in early.output  # ended at T2, not before
    r = runner.invoke(main, ["prune", "--dsn", dsn, "--graph", "shopgraph", "--before", "2026-03-01", "--yes"])
    assert r.exit_code == 0, r.output
    assert _names(b, "MATCH (c:Customers__closed) RETURN c.email") == []
    assert _names(b, "MATCH ()-[e:ORDERS_CUSTOMER__closed]->() RETURN e") == []
    assert _names(b, "MATCH (c:Customers) RETURN c.email") == ["ada@new.example", "brook@example.com", None]
    logged = conn.execute("SELECT counts FROM governed_ontology.prune_log WHERE graph = 'shopgraph' "
                          "ORDER BY pruned_at").fetchall()
    assert [r[0] for r in logged] == [{}, {"Customers": 1, "ORDERS_CUSTOMER": 1}]  # every run with --yes


@pytest.mark.integration
def test_community_has_no_time_slices_and_metrics_and_simulate_work(community, tmp_path):
    import copy

    from governed_ontology import metrics
    from governed_ontology.spec import Metric
    dsn, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    with pytest.raises(backend.QueryError, match="Enterprise"):
        b.query("MATCH (n) RETURN n", ["n"], graph="shopgraph", known_at="2026-01-01")
    # simulate a proposed neo4j spec in throwaway plain PostgreSQL graphs: Neo4j is not written
    governance.install(conn)
    governance.propose(conn, spec)
    with conn.transaction():
        conn.execute("SET LOCAL ROLE reviewer")
        governance.approve(conn, spec.graph, spec.version)
    governance.record_apply(conn, spec)
    # metrics read the rows into temporary tables and run the plain store's SQL on them
    count = Metric.from_dict("orders_by_region", {"label": "Orders", "aggregate": "count",
                                                  "via": ["ORDERS_CUSTOMER"], "group_by": ["Customers.region"]})
    got = metrics._evaluate(conn, "shopgraph", count, {}, None, None, None, None)
    assert {r["group"]["Customers.region"]: r["value"] for r in got["rows"]} == {"north": 2, "south": 1}
    v2 = copy.deepcopy(spec)
    v2.version += 1
    v2.labels["Orders"].readers.remove("sales")
    path = tmp_path / "v2.yaml"
    path.write_text(v2.to_yaml(), encoding="utf-8")
    before = b._run("MATCH (n) RETURN count(n) AS n")[0]["n"]
    r = CliRunner().invoke(main, ["simulate", "--dsn", dsn, "--source", dsn, "--graph", "shopgraph",
                                  "--spec", str(path), "--role", "sales_north", "--json"])
    assert r.exit_code == 0, r.output
    import json
    orders = json.loads(r.output)["roles"]["sales_north"]["labels"]["Orders"]
    assert orders["approved"] == 3 and orders["proposed"] == 0 and orders["lost"] == 3
    assert b._run("MATCH (n) RETURN count(n) AS n")[0]["n"] == before


@pytest.mark.integration
def test_the_dashboard_draws_expands_and_searches_with_cypher(community):
    from governed_ontology.dashboard import Data
    dsn, conn, spec = community
    governance.install(conn)
    governance.propose(conn, spec)
    with conn.transaction():
        conn.execute("SET LOCAL ROLE reviewer")
        governance.approve(conn, spec.graph, spec.version)
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    governance.record_apply(conn, spec)
    d = Data(dsn, "shopgraph")
    s = d.session()
    assert s["store"] == "neo4j" and s["language"] == "cypher" and s["has_past"] is False
    g = d.graph_at()["graph"]
    assert {v["text"] for v in g["vertices"] if v["label"] == "Customers"} == {"Ada", "Brook", "Cyd"} and g["edges"]
    ada = d.search("ADA")["found"][0]
    near = d.neighbours("Customers", ada["key"])["graph"]
    assert {v["label"] for v in near["vertices"]} == {"Customers", "Orders"}
    assert near["edges"][0]["to"] == ["Customers", ada["key"]]
    card = d.node("Customers", ada["key"])
    assert card["vertex"]["properties"]["name"] == "Ada" and card["history"] is None
    assert d.search("x' OR 1=1 //")["found"] == []


# ---------------------------------------------------------------- Enterprise (opt-in)

@pytest.fixture
def enterprise(plain_database, neo4j_ee_server, monkeypatch):
    _use(monkeypatch, neo4j_ee_server)
    with db.connect(plain_database) as conn:
        roles(conn)
        spec = drafted(conn)
        b = backend.for_spec(conn, spec)
        b.apply(spec, indexes=True)
        b.load(conn, spec, T1)
        yield conn, spec, b
    _wipe(neo4j_ee_server)


@pytest.mark.integration
def test_enterprise_audit_finds_no_leak_and_no_drift(enterprise):
    conn, spec, b = enterprise
    results = b.audit(spec, READERS) + b.audit_without_grants(spec)
    assert results and all(r.ok for r in results), [str(r) for r in results if not r.ok]
    assert not [r for r in results if r.missing], [str(r) for r in results if r.missing]
    assert b.grant_drift(spec) == []
    # what each role sees, written out
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales_north") == ["Ada", "Cyd"]
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales") == []  # belongs to no region
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "finance") == []
    with pytest.raises(backend.PermissionDenied):
        b.query("MATCH (n) RETURN n", ["n"], graph="shopgraph", role="no_such_role")


@pytest.mark.integration
def test_enterprise_hidden_rows_do_not_show_on_any_path(enterprise):
    conn, spec, b = enterprise
    q = lambda c: _names(b, c, "sales_north")  # noqa: E731
    brook = _names(b, "MATCH (c:Customers {name: 'Brook'}) RETURN elementId(c)")[0]
    assert "Brook" not in str(q("MATCH (n) RETURN properties(n)"))
    assert q("MATCH (n:Customers) RETURN count(n)") == [2]
    assert q(f"MATCH (n) WHERE elementId(n) = '{brook}' RETURN n") == []
    assert q("MATCH (o:Orders)-[e]->(c:Customers) RETURN c.name") == ["Ada", "Cyd"]
    assert q("MATCH (o:Orders {id: 101})-[e]->() RETURN type(e)") == ["ORDERS_PRODUCT"]  # not to Brook
    assert q("MATCH ()-[*1..3]-(m:Customers) RETURN DISTINCT m.name") == ["Ada", "Cyd"]
    assert q("MATCH p = shortestPath((a:Customers {name: 'Ada'})-[*..6]-(b:Customers {name: 'Brook'})) "
             "RETURN length(p)") == []
    with pytest.raises(backend.QueryError):
        b.query("CREATE (x:Customers {name: 'Eve'}) RETURN x", ["x"], graph="shopgraph", role="sales_north")
    # history is out of every reader's sight
    conn.execute("UPDATE shop.customers SET email = 'ada@new.example' WHERE id = 1")
    b.load(conn, spec, T2)
    assert q("MATCH (c:Customers__closed) RETURN c.name") == []
    assert q("MATCH (c:Customers) RETURN c.email") == ["ada@new.example", None]


@pytest.mark.integration
def test_enterprise_readable_labels_follow_the_session_role(enterprise):
    conn, spec, b = enterprise
    with conn.transaction():
        conn.execute("SET LOCAL ROLE sales_north")
        seen = dict(b.readable_labels("shopgraph"))
    assert "Customers" in seen and "Orders" in seen and "Payments" not in seen
    assert seen["ORDERS_CUSTOMER"] is True


@pytest.mark.integration
def test_enterprise_drift_and_fail_open_denies_are_reported(enterprise):
    conn, spec, b = enterprise
    b._run("GRANT MATCH {*} ON GRAPH `neo4j` NODES * TO PUBLIC", system=True)
    try:
        assert any(d.startswith("PUBLIC:") for d in b.grant_drift(spec))
    finally:
        b._run("REVOKE GRANT MATCH {*} ON GRAPH `neo4j` NODES * FROM PUBLIC", system=True)
    b._run("GRANT MATCH {*} ON GRAPH `neo4j` NODES Payments TO `go_shopgraph__support`", system=True)
    b._run("DENY MATCH {*} ON GRAPH `neo4j` FOR (n:Payments) WHERE n.card_last4 = '4242' TO `go_shopgraph__support`",
           system=True)
    drift = b.grant_drift(spec)
    assert any("go_shopgraph__support" in d and "Payments" in d for d in drift)
    lint = [r for r in b.audit(spec, ["support"]) if r.probe == "deny_with_property"]
    assert lint and not lint[0].ok
    # a member that leaves a region keeps its Neo4j privilege until the next apply: reported as drift
    conn.execute("REVOKE region_north FROM sales_north")
    try:
        assert any("go_shopgraph__sales_north" in d for d in b.grant_drift(spec))
        b.grant(spec)
        assert not any("go_shopgraph__sales_north" in d for d in b.grant_drift(spec))
        assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales_north") == []
    finally:
        conn.execute("GRANT region_north TO sales_north")
    b.grant(spec)
    assert b.grant_drift(spec) == []


@pytest.mark.integration
def test_enterprise_an_unfinished_apply_refuses_readers_until_it_completes(enterprise, monkeypatch):
    from governed_ontology import neo4j_backend
    conn, spec, b = enterprise
    compile_role, done = neo4j_backend.compile_role, []

    def stop_after_one(*a, **kw):  # the connection drops after the first role is rewritten
        if done:
            raise RuntimeError("connection lost")
        done.append(1)
        return compile_role(*a, **kw)

    monkeypatch.setattr(neo4j_backend, "compile_role", stop_after_one)
    with pytest.raises(RuntimeError):
        b.grant(spec)
    monkeypatch.setattr(neo4j_backend, "compile_role", compile_role)
    with pytest.raises(backend.PermissionDenied, match="apply --reapply"):
        b.query("MATCH (c:Customers) RETURN c.name", ["n"], graph="shopgraph", role="sales_north")
    assert any(r.probe == "apply_unfinished" and not r.ok for r in b.audit(spec, ["sales_north"]))
    b.grant(spec)
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales_north") == ["Ada", "Cyd"]
    assert all(r.ok for r in b.audit(spec, READERS))


@pytest.mark.integration
def test_enterprise_grants_count_only_once_their_apply_commits(enterprise):
    conn, spec, b = enterprise
    # every role rewritten, then the PostgreSQL transaction (apply_log) fails
    with pytest.raises(RuntimeError), conn.transaction():
        b.grant(spec)
        raise RuntimeError("apply_log insert failed")
    with pytest.raises(backend.PermissionDenied, match="did not complete"):
        b.query("MATCH (c:Customers) RETURN c.name", ["n"], graph="shopgraph", role="sales_north")
    with conn.transaction():
        b.grant(spec)
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales_north") == ["Ada", "Cyd"]


@pytest.mark.integration
def test_enterprise_reads_wait_for_an_apply_in_progress(enterprise, plain_database):
    import threading
    conn, spec, b = enterprise
    got: list = []
    with db.connect(plain_database) as applier, applier.transaction():
        # what apply holds until its apply_log row commits
        governance.lock(applier, "shopgraph")

        def read() -> None:
            with db.connect(plain_database) as rc:
                got.append(neo4j_backend.Neo4jBackend(rc).query(
                    "MATCH (c:Customers) RETURN c.name", ["n"], graph="shopgraph", role="sales_north"))

        t = threading.Thread(target=read)
        t.start()
        t.join(2)
        assert t.is_alive() and not got  # waiting on the apply
    t.join(30)
    assert not t.is_alive() and len(got[0]) == 2


def _role_grants(b, graph: str, role: str) -> list[str]:
    name = neo4j_backend.principal(graph, role)
    if name not in {r["role"] for r in b._run("SHOW ROLES YIELD role RETURN role", system=True)}:
        return []
    return [r["command"] for r in b._run(f"SHOW ROLE `{name}` PRIVILEGES AS COMMANDS", system=True)]


@pytest.mark.integration
def test_enterprise_a_load_narrows_the_applied_spec_after_apply(enterprise, plain_database):
    import copy
    import threading

    from psycopg.types.json import Jsonb

    from governed_ontology import cli
    conn, spec, b = enterprise
    governance.install(conn)
    conn.execute("INSERT INTO governed_ontology.ontology_version (graph, version, spec, status) "
                 "VALUES ('shopgraph', %s, %s, 'certified')", (spec.version, Jsonb(spec.to_dict())))
    governance.record_apply(conn, spec)
    # a label support reads in v1 and that the apply running meanwhile (v2) takes away from it
    removed = next(n for n, l in spec.labels.items()
                   if not l.is_edge and not l.row_acl and n != "Payments" and "support" in l.readers)
    v2 = copy.deepcopy(spec)
    v2.version = spec.version + 1
    v2.labels[removed].readers.remove("support")
    # the load read v1, from a spec file that also gives support Payments: never granted from it
    stale = copy.deepcopy(spec)
    stale.labels["Payments"].readers.append("support")
    stale.labels.pop("PAYMENTS_ORDER", None)  # a label the file leaves out, revoked from the applied spec
    assert any("Payments" in c for c in _role_grants(b, "shopgraph", "finance"))
    assert _count_as(b, removed, "support") > 0
    conn.execute("REVOKE SELECT ON shop.payments FROM finance")
    failed: list[Exception] = []
    try:
        tables = introspect.read_tables(conn, spec.schema)
        with db.connect(plain_database) as applier, applier.transaction():
            governance.lock(applier, "shopgraph")  # apply of v2 starts

            def load() -> None:
                try:
                    with db.connect(plain_database) as lc:
                        cli._follow_source_revokes(lc, tables, stale)
                except Exception as e:  # noqa: BLE001 - reported by the assertion below
                    failed.append(e)

            t = threading.Thread(target=load)
            t.start()
            t.join(2)
            assert t.is_alive()  # the narrowing waits for the apply
            applier.execute("INSERT INTO governed_ontology.ontology_version (graph, version, spec, status) "
                            "VALUES ('shopgraph', %s, %s, 'certified')", (v2.version, Jsonb(v2.to_dict())))
            neo4j_backend.Neo4jBackend(applier).grant(v2)
            governance.record_apply(applier, v2)
        t.join(60)
        assert not t.is_alive() and not failed, failed
    finally:
        conn.execute("GRANT SELECT ON shop.payments TO finance")
    assert not any("Payments" in c for c in _role_grants(b, "shopgraph", "finance"))
    assert not any("Payments" in c for c in _role_grants(b, "shopgraph", "support"))
    assert _count_as(b, removed, "support") == 0  # v2's removal held: the stale v1 was not written back
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales_north") == ["Ada", "Cyd"]


def _count_as(b, label: str, role: str) -> int:
    try:
        return _names(b, f"MATCH (n:`{label}`) RETURN count(n)", role)[0]
    except backend.PermissionDenied:  # the role reads nothing at all
        return 0


@pytest.mark.integration
def test_enterprise_grant_leaves_other_graphs_principals(enterprise):
    conn, spec, b = enterprise
    # graphs whose names extend or shorten shopgraph, as if applied to other databases of this DBMS;
    # shopgraph_ (which would give go_shopgraph___sales) is refused by spec validation
    others = ["go_shopgraphx__sales", "go_shop__sales", "go_shopgraph2__finance"]
    stale = "go_shopgraph__gone"  # this graph's own, no longer in the spec
    for name in others + [stale]:
        b._run(f"CREATE USER `{name}` SET PASSWORD 'x-password-1' CHANGE NOT REQUIRED", system=True)
        b._run(f"CREATE ROLE `{name}`", system=True)
    b.grant(spec)
    users = {r["user"] for r in b._run("SHOW USERS YIELD user RETURN user", system=True)}
    roles_ = {r["role"] for r in b._run("SHOW ROLES YIELD role RETURN role", system=True)}
    assert set(others) <= users and set(others) <= roles_
    assert stale not in users and stale not in roles_
    assert not any(name in d for d in b.grant_drift(spec) for name in others)


@pytest.mark.integration
def test_enterprise_mcp_reader_gets_its_labels_and_their_meaning(enterprise, plain_database):
    from governed_ontology import governance
    conn, spec, b = enterprise
    governance.install(conn)
    governance.propose(conn, spec)
    with conn.transaction():
        conn.execute("SET LOCAL ROLE reviewer")
        governance.approve(conn, spec.graph, spec.version)
    governance.record_apply(conn, spec)
    t = Tools(plain_database, "shopgraph", role_of=lambda: "sales_north")
    labels = {l["label"]: l for l in t.labels()}
    assert "Customers" in labels and "Payments" not in labels
    assert labels["Customers"]["properties"] == ["id", "name", "region", "email"]
    rows = t.query("MATCH (c:Customers) RETURN c", ["c"])["rows"]
    assert sorted(r["c"]["properties"]["name"] for r in rows) == ["Ada", "Cyd"]


@pytest.mark.integration
def test_enterprise_cli_audit_passes(enterprise, plain_database, tmp_path):
    conn, spec, b = enterprise
    path = tmp_path / "ontology.yaml"
    path.write_text(spec.to_yaml(), encoding="utf-8")
    r = CliRunner().invoke(main, ["audit", "--dsn", plain_database, "--graph", "shopgraph", "--spec", str(path)])
    assert r.exit_code == 0, r.output
    assert "0 leaking probe(s)" in r.output and "0 grant drift(s)" in r.output


def _at(b, cypher, role=None, **when):
    import json
    return sorted((json.loads(r[0]) for r in b.query(cypher, ["x"], graph="shopgraph", role=role, **when)),
                  key=json.dumps)


def _history(conn, spec, b) -> datetime:
    """T2 changes Ada's email and moves Brook to the north; returns a wall-clock instant before that load."""
    before = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    conn.execute("UPDATE shop.customers SET email = 'ada@new.example' WHERE id = 1")
    conn.execute("UPDATE shop.customers SET region = 'north' WHERE id = 2")
    b.load(conn, spec, T2)
    return before


@pytest.mark.integration
def test_enterprise_as_of_and_known_at_read_a_slice_with_the_same_privileges(enterprise):
    conn, spec, b = enterprise
    before_t2 = _history(conn, spec, b)
    north = lambda c, **w: _at(b, c, "sales_north", **w)  # noqa: E731
    assert north("MATCH (c:Customers) RETURN c.name") == ["Ada", "Brook", "Cyd"]
    # in January Brook was in the south: that version's _acl is region_south, which sales_north is not in
    assert north("MATCH (c:Customers) RETURN c.name", as_of="2026-01-15") == ["Ada", "Cyd"]
    assert north("MATCH (c:Customers {name: 'Ada'}) RETURN c.email", as_of="2026-01-15") == ["ada@example.com"]
    assert "Brook" not in str(north("MATCH (n) RETURN properties(n)", as_of="2026-01-15"))
    assert north("MATCH ()-[*1..3]-(m:Customers) RETURN DISTINCT m.name", as_of="2026-01-15") == ["Ada", "Cyd"]
    assert north("MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c) RETURN o.id", as_of="2026-01-15") == [100, 102]
    # known_at: what the graph held before the T2 load ran, whatever valid time
    assert north("MATCH (c:Customers) RETURN c.email", known_at=before_t2.isoformat()) == ["ada@example.com", None]
    with pytest.raises(backend.QueryError):
        b.query("CREATE (x:Customers {name: 'Eve'}) RETURN x", ["x"], graph="shopgraph", role="sales_north",
                as_of="2026-01-15")
    assert _at(b, "MATCH (c:Customers) RETURN c.name", "finance", as_of="2026-01-15") == []  # no grant there either
    # the probes of audit, run in the slice, against the rows valid then
    results = b.audit(spec, READERS, as_of=datetime(2026, 1, 15, tzinfo=UTC))
    results += b.audit_without_grants(spec, as_of=datetime(2026, 1, 15, tzinfo=UTC))
    assert results and all(r.ok for r in results), [str(r) for r in results if not r.ok]
    assert not [r for r in results if r.missing], [str(r) for r in results if r.missing]
    assert b.grant_drift(spec) == []  # a slice's copied privileges are not drift
    assert all(r.ok for r in b.audit(spec, READERS))


@pytest.mark.integration
def test_enterprise_the_past_needs_the_access_of_then_and_of_now(enterprise):
    conn, spec, b = enterprise
    conn.execute("CREATE ROLE all_regions IN ROLE sales, region_north, region_south")
    try:
        _past_access(conn, spec, b)
    finally:
        conn.execute("DROP ROLE all_regions")


def _past_access(conn, spec, b) -> None:
    spec.labels["Payments"].readers = ["finance"]
    b.apply(spec)
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")  # Cyd: north, then south
    b.load(conn, spec, T2)
    q, jan, feb = "MATCH (c:Customers) RETURN c.name", "2026-01-15", "2026-02-15"
    assert _at(b, q, "sales_north", as_of=jan) == ["Ada"]
    assert _at(b, q, "all_regions", as_of=jan) == ["Ada", "Brook", "Cyd"]
    days = [datetime(2026, m, 15, tzinfo=UTC) for m in (1, 2, 3)]

    def changed(role, a, z):
        with conn.transaction(), db.as_role(conn, role):
            return changes.compare(conn, "shopgraph", a, z)
    moved = changed("all_regions", *days[:2])
    assert [(x["key"], x["fields"]) for x in moved["changes"]] == [("[3]", {"region": ["north", "south"]})]
    assert [x["change"] for x in changed("sales_north", *days[:2])["changes"]] == []
    spec.labels["Payments"].readers = ["finance", "sales"]
    b.apply(spec)
    b.load(conn, spec, T3)  # no row changes: only who reads Payments
    pay = "MATCH (p:Payments) RETURN p.id"
    assert _at(b, pay, "sales_north") == [1000, 1001]
    assert _at(b, pay, "sales_north", as_of=feb) == [] == _at(b, pay, "sales_north", as_of=jan)
    assert _at(b, pay, "finance", as_of=feb) == [1000, 1001]
    late = changed("sales_north", *days[1:])
    assert late["not_compared"] == ["Payments"] and late["changes"] == []
    for day in (jan, feb):
        results = b.audit(spec, [*READERS, "all_regions"], as_of=datetime.fromisoformat(day).replace(tzinfo=UTC))
        assert results and not [str(r) for r in results if not r.ok or r.missing]
    b.snapshot(spec, datetime(2026, 1, 15, tzinfo=UTC), "jancopy")  # both rules hold in a copy
    copy = neo4j_backend.Neo4jBackend(conn, b.driver, "jancopy")
    try:
        def names(role, query):
            return sorted(db.loads(r[0]) for r in copy.query(query, ["x"], graph="jancopy", role=role))
        assert names("sales_north", q) == ["Ada"]
        assert names("all_regions", q) == ["Ada", "Brook", "Cyd"]
        assert names("sales_north", pay) == [] and names("finance", pay) == [1000, 1001]
    finally:
        b._run("DROP DATABASE jancopy IF EXISTS", system=True)


def test_a_slice_asks_for_both_row_acl_values():
    both = neo4j_backend.BOTH
    assert neo4j_backend._slice_acl({"_acl": "a", "_acl_now": "b"}) == {"_acl": "a" + both + "b"}
    assert neo4j_backend._slice_acl({"_acl": "", "_acl_now": "b"}) == {"_acl": ""}  # nobody stays nobody
    assert neo4j_backend._slice_acl({"_acl_now": "b"}) == {"_acl": "b"} == neo4j_backend._slice_acl({"_acl": "b"})
    cmd = "GRANT MATCH {*} ON GRAPH `g` FOR (n:C) WHERE n._acl IN ['a', 'b', 'it\\'s'] TO `go_g__r`"
    wide = neo4j_backend._with_both(cmd, {"a" + both + "b", "a" + both + "c", "b" + both + "it's"})
    assert "'a\\nb'" in wide and "'b\\nit\\'s'" in wide and "c'" not in wide and wide.endswith(" TO `go_g__r`")
    one = "GRANT MATCH {*} ON GRAPH `g` FOR (n:C) WHERE n._acl = 'a' TO `go_g__r`"
    assert neo4j_backend._with_both(one, {"a" + both + "b"}) == one.replace("= 'a'", "IN ['a']")
    assert neo4j_backend._with_both("GRANT ACCESS ON DATABASE `g` TO `r`", {"a" + both + "b"}).endswith("TO `r`")


@pytest.mark.integration
def test_enterprise_time_slices_are_shared_rebuilt_and_dropped(enterprise, monkeypatch):
    conn, spec, b = enterprise
    _history(conn, spec, b)
    q = "MATCH (c:Customers) RETURN count(c)"
    assert _at(b, q, "sales_north", as_of="2026-01-10") == [2]
    assert _at(b, q, "sales_north", as_of="2026-01-20") == [2]
    assert len(b._slices("shopgraph")) == 1  # nothing changed between the two instants: one slice
    assert _at(b, q, "sales_north", as_of=T2.isoformat()) == [3]
    assert _at(b, q, "sales_north", as_of="2030-01-01") == [3]
    assert len(b._slices("shopgraph")) == 1  # at or after the last change: the graph's own database
    first = b._slices("shopgraph")[0]
    conn.execute("INSERT INTO shop.customers VALUES (4, 'Dee', 'north', NULL)")
    b.load(conn, spec, T3)
    assert _at(b, q, "sales_north", as_of="2026-01-10") == [2]  # the load changed history: built again
    assert first not in b._slices("shopgraph")[:1]
    monkeypatch.setenv(neo4j_backend.ENV_SLICES, "1")
    assert _at(b, q, "sales_north", as_of="2026-02-10") == [3]
    assert len(b._slices("shopgraph")) == 1
    # a slice dropped under a query is built again
    b._drop_slices("shopgraph")
    assert _at(b, q, "sales_north", as_of="2026-02-10") == [3]
    b.grant(spec)
    assert b._slices("shopgraph") == []  # apply drops them: their privileges were copied from the old ones


def _record(conn, spec) -> None:
    from psycopg.types.json import Jsonb
    governance.install(conn)
    conn.execute("INSERT INTO governed_ontology.ontology_version (graph, version, spec, status) "
                 "VALUES (%s, %s, %s, 'certified')", (spec.graph, spec.version, Jsonb(spec.to_dict())))


def _renamed(spec) -> Spec:
    v2 = Spec.from_dict(spec.to_dict())
    v2.version = spec.version + 1
    customer = v2.labels.pop("Customers")
    customer.name, customer.renamed_from = "Customer", "Customers"
    placed = v2.labels.pop("ORDERS_CUSTOMER")
    placed.name, placed.renamed_from, placed.to_label = "PLACED_BY", "ORDERS_CUSTOMER", "Customer"
    v2.labels.update({"Customer": customer, "PLACED_BY": placed})
    for l in v2.labels.values():
        if l.is_edge and l.from_label == "Customers":
            l.from_label = "Customer"
        if l.is_edge and l.to_label == "Customers":
            l.to_label = "Customer"
    v2.validate()
    return v2


@pytest.mark.integration
def test_enterprise_renamed_from_keeps_history_and_a_stopped_rename_is_finished(enterprise, monkeypatch):
    conn, spec, b = enterprise
    _record(conn, spec)
    governance.record_apply(conn, spec)
    _history(conn, spec, b)
    v2 = _renamed(spec)
    _record(conn, v2)
    move, moved = neo4j_backend.Neo4jBackend._move, []

    def stop_after_one(self, *a):  # the apply stops after the first label moved
        if moved:
            raise RuntimeError("connection lost")
        moved.append(a)
        return move(self, *a)
    monkeypatch.setattr(neo4j_backend.Neo4jBackend, "_move", stop_after_one)
    with pytest.raises(RuntimeError), conn.transaction():
        b.apply(v2)
        governance.record_apply(conn, v2)
    monkeypatch.setattr(neo4j_backend.Neo4jBackend, "_move", move)
    # half renamed, under v1 in PostgreSQL: readers, loads and narrowing grants are refused
    with pytest.raises(backend.PermissionDenied, match="did not complete"):
        b.query("MATCH (c) RETURN c.name", ["n"], graph="shopgraph", role="sales_north")
    with pytest.raises(ValueError, match="stopped while renaming"):
        b.load(conn, spec, T3)
    with pytest.raises(backend.BackendError, match="stopped while renaming"):
        b.grant(spec)
    # the next apply finishes the recorded renames, whatever was moved before
    with conn.transaction():
        b.apply(v2)
        governance.record_apply(conn, v2)
    with conn.transaction():
        b.apply(v2)  # renamed_from left in the spec: applying again changes nothing
    north = lambda c, **w: _at(b, c, "sales_north", **w)  # noqa: E731
    assert north("MATCH (c:Customer) RETURN c.name") == ["Ada", "Brook", "Cyd"]
    assert north("MATCH (c:Customers) RETURN c.name") == []
    assert north("MATCH (c:Customer) RETURN c.name", as_of="2026-01-15") == ["Ada", "Cyd"]  # history moved too
    assert north("MATCH (o)-[:PLACED_BY]->(c:Customer) RETURN o.id", as_of="2026-01-15") == [100, 102]
    assert _names(b, "MATCH (c:Customers__closed) RETURN c") == []
    stats = b.load(conn, v2, T3)
    assert not stats.retired and not stats.closed.get("Customer")
    assert all(r.ok for r in b.audit(v2, READERS)), [str(r) for r in b.audit(v2, READERS) if not r.ok]


@pytest.mark.integration
def test_enterprise_rename_never_merges_two_labels(enterprise):
    conn, spec, b = enterprise
    v2 = Spec.from_dict(spec.to_dict())
    v2.version = spec.version + 1
    v2.labels["Products"].renamed_from = "Payments"  # both labels hold rows
    with pytest.raises(ValueError, match="would merge them"), conn.transaction():
        b.apply(v2)
    assert b._pending("shopgraph") is None
    assert _names(b, "MATCH (p:Products) RETURN count(p)") == [2]


@pytest.mark.integration
def test_enterprise_snapshot_is_a_database_with_the_same_privileges(enterprise, monkeypatch):
    conn, spec, b = enterprise
    _history(conn, spec, b)
    target = b.snapshot(spec, datetime(2026, 1, 15, tzinfo=UTC), "shopjan")
    assert target.graph == "shopjan"
    with pytest.raises(ValueError, match="already exists"):
        b.snapshot(spec, datetime(2026, 1, 15, tzinfo=UTC), "shopjan")
    with pytest.raises(ValueError, match="lower case"):
        b.snapshot(spec, datetime(2026, 1, 15, tzinfo=UTC), "shop_jan")

    def lost(*a, **kw):
        raise RuntimeError("connection lost")
    with monkeypatch.context() as m:
        m.setattr(neo4j_backend.Neo4jBackend, "_copy", lost)
        with pytest.raises(RuntimeError):
            b.snapshot(spec, datetime(2026, 1, 15, tzinfo=UTC), "shopfeb")
    assert not b._run("SHOW DATABASES YIELD name WHERE name = 'shopfeb' RETURN name", system=True)
    monkeypatch.setenv(neo4j_backend.ENV_DATABASE, "shopjan")
    snap = neo4j_backend.Neo4jBackend(conn)
    rows = snap.query("MATCH (c:Customers) RETURN c.name, c._snapshot_of, c._valid_from", ["n", "s", "v"],
                      graph="shopjan", role="sales_north")
    assert sorted(r[0] for r in rows) == ['"Ada"', '"Cyd"']
    assert {r[2] for r in rows} == {"null"} and all("2026-01-15" in r[1] for r in rows)
    assert all(x.ok for x in snap.audit(target, READERS)), [str(x) for x in snap.audit(target, READERS) if not x.ok]
    assert snap.grant_drift(target) == [] and b.grant_drift(spec) == []
    b._run("DROP DATABASE shopjan IF EXISTS WAIT", system=True)


def test_time_slice_helpers():
    cmd = "GRANT MATCH {*} ON GRAPH `neo4j` FOR (n:Customers) WHERE n._acl = 'region_north' TO `go_shopgraph__sales`"
    assert neo4j_backend._on_database(cmd, "neo4j") and not neo4j_backend._on_database(cmd, "neo4jx")
    moved = neo4j_backend._moved(cmd, "neo4j", "go-at.abc.def")
    assert moved.startswith("GRANT MATCH {*} ON GRAPH `go-at.abc.def` FOR") and moved.endswith("`go_shopgraph__sales`")
    access = neo4j_backend._moved("GRANT ACCESS ON DATABASE neo4j TO `go_x__r`", "neo4j", "go-at.a.b")
    assert access == "GRANT ACCESS ON DATABASE `go-at.a.b` TO `go_x__r`"
    prefix = neo4j_backend.slice_prefix("shopgraph")
    assert prefix.startswith("go-at.") and "_" not in prefix and prefix != neo4j_backend.slice_prefix("shopgraph2")
    assert "$k" not in neo4j_backend._valid_at(False) and "_closed_at" in neo4j_backend._valid_at(True)
    assert neo4j_backend._open_name("Customers__closed") == "Customers" == neo4j_backend._open_name("Customers")
    assert neo4j_backend.DATABASE_NAME.match("shopjan") and not neo4j_backend.DATABASE_NAME.match("shop_jan")


@pytest.mark.integration
def test_enterprise_a_tag_keeps_its_slice_and_its_versions(enterprise, monkeypatch):
    conn, spec, b = enterprise
    monkeypatch.setenv("GOVERNED_ONTOLOGY_NEO4J_SLICES", "1")
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3; "
                 "UPDATE shop.customers SET name = 'Ada 2' WHERE id = 1")
    b.load(conn, spec, T2)
    conn.execute("UPDATE shop.customers SET name = 'Ada L' WHERE id = 1")
    b.load(conn, spec, T3)
    jan = datetime(2026, 1, 15, tzinfo=UTC)
    instants.add_tag(conn, "shopgraph", "january", jan)
    pinned = b.pin("shopgraph", jan)
    assert b._slices("shopgraph") == [pinned]
    q = "MATCH (c:Customers) RETURN c.name"
    assert _at(b, q, "sales_north", as_of="2026-02-15") == ["Ada 2"]
    assert len(b._slices("shopgraph")) == 2 and pinned in b._slices("shopgraph")  # outside the limit of one
    policy = prune.Policy(timedelta(days=1))
    dry = b.prune("shopgraph", policy=policy)
    assert dry.lost == [T2] and b.prune("shopgraph", policy=policy, apply=True) == dry
    assert _at(b, q, "sales_north", as_of=jan.isoformat()) == ["Ada"]  # Cyd's later region still counts
    assert pinned not in b._slices("shopgraph")  # built again after the change, the old one dropped
    assert instants.thinned(conn, "shopgraph", T2) == [T1, T3]
    results = b.audit(spec, READERS, as_of=jan)
    assert results and not [str(r) for r in results if not r.ok or r.missing]
    instants.drop_tag(conn, "shopgraph", "january")
    b.pin("shopgraph")
    assert b.prune("shopgraph", policy=policy, apply=True).lost == [T1]
