"""The memgraph store: governance in PostgreSQL, the graph in Memgraph, access by Memgraph Enterprise privileges.

Unit tests check the privileges written for a spec. Community tests run in CI: loading, history,
read-only queries, and that apply refuses an edition without privileges. Enterprise tests run only
when GOVERNED_ONTOLOGY_MEMGRAPH_LICENSE and GOVERNED_ONTOLOGY_MEMGRAPH_ORGANIZATION are set (see conftest).
"""

from datetime import UTC, datetime

import pytest
from click.testing import CliRunner
from conftest import MEMGRAPH_PASSWORD, MEMGRAPH_USER
from test_e2e import T1, T2, roles

from governed_ontology import backend, db, governance, introspect, memgraph_backend, neo4j_backend
from governed_ontology.cli import main
from governed_ontology.mcp_server import ToolError, Tools
from governed_ontology.spec import Spec, SpecError

T3 = datetime(2026, 3, 1, tzinfo=UTC)
READERS = ["sales", "sales_north", "support", "finance"]


def drafted(conn) -> Spec:
    spec, _ = introspect.draft_spec(introspect.read_tables(conn, "shop"), "shopgraph", "shop")
    spec.approvers = ["ontology_owner"]
    spec.store = "memgraph"
    for l in spec.labels.values():
        l.row_acl = None
    return spec


def small_spec(**extra) -> Spec:
    labels = {
        "Customers": {"kind": "vertex", "source": {"table": "customers", "key": ["id"]}, "properties": ["id", "region"],
                      "readers": ["sales", "support"]},
        "Orders": {"kind": "vertex", "source": {"table": "orders", "key": ["id"]}, "readers": ["sales"]},
        "ORDERS_CUSTOMER": {"kind": "edge", "source": {"table": "orders", "from": "Orders", "to": "Customers",
                                                       "from_columns": ["id"], "to_columns": ["customer_id"]},
                            "readers": ["sales"]},
    }
    return Spec.from_dict({"graph": "shopgraph", "version": 1, "store": "memgraph", "labels": labels} | extra)


# ---------------------------------------------------------------- unit


def test_spec_store_memgraph_is_checked():
    assert small_spec().store == "memgraph"
    with pytest.raises(SpecError, match="vle_roles applies to Apache AGE only: Memgraph"):
        small_spec(policy={"vle_roles": ["graph_admin"]})
    bad = small_spec().to_dict()
    bad["labels"]["Customers"]["row_acl"] = {"column": "region", "role": "region_{value}"}
    with pytest.raises(SpecError, match="row ACL needs privileges on a property's value"):
        Spec.from_dict(bad)
    bad = small_spec().to_dict()
    bad["labels"]["Orders__closed"] = bad["labels"].pop("Orders")
    with pytest.raises(SpecError, match="reserved in the memgraph store"):
        Spec.from_dict(bad)
    with pytest.raises(SpecError, match="the memgraph store names its roles"):
        Spec.from_dict(small_spec().to_dict() | {"graph": "shop__x"})
    with pytest.raises(SpecError, match="store must be age, postgres, neo4j or memgraph"):
        Spec.from_dict(small_spec().to_dict() | {"store": "janus"})


def test_privileges_read_only_what_the_role_reads():
    spec = small_spec()
    sales = memgraph_backend.compile_user(spec, "memgraph", "sales_north", {"sales_north", "sales"})
    u = "go_shopgraph__sales_north"
    assert sales == [
        f"GRANT DATABASE memgraph TO {u}",
        f"GRANT MATCH TO {u}",  # the only clause privilege: no CREATE, SET, DELETE, MERGE
        f"GRANT READ ON NODES CONTAINING LABELS :Customers MATCHING EXACTLY TO {u}",
        f"GRANT READ {{*}} ON NODES CONTAINING LABELS :Customers MATCHING EXACTLY TO {u}",
        f"GRANT READ ON NODES CONTAINING LABELS :Orders MATCHING EXACTLY TO {u}",
        f"GRANT READ {{*}} ON NODES CONTAINING LABELS :Orders MATCHING EXACTLY TO {u}",
        f"GRANT READ ON EDGES OF TYPE :ORDERS_CUSTOMER TO {u}",
        f"GRANT READ {{*}} ON EDGES OF TYPE :ORDERS_CUSTOMER TO {u}",
    ]
    support = memgraph_backend.compile_user(spec, "memgraph", "support", {"support"})
    assert not any("Orders" in c for c in support)
    assert memgraph_backend.compile_user(spec, "memgraph", "nobody", {"nobody"}) == [
        "GRANT DATABASE memgraph TO go_shopgraph__nobody", "GRANT MATCH TO go_shopgraph__nobody"]
    text = backend.render(spec)
    assert "DENY" not in text and "LABELS *" not in text and "CREATE USER go_shopgraph__sales IDENTIFIED BY" in text


def test_procedure_calls_are_found_outside_strings_and_names():
    found = lambda q: bool(memgraph_backend._CALL.search(memgraph_backend._cypher_text(q)))  # noqa: E731
    assert found("CALL algo.all_simple_paths(a, b, [], 3) YIELD path RETURN path")
    assert found("MATCH (n) call { RETURN 1 AS x } RETURN x")
    assert found("MATCH (n) /* c */ CALL mg.procedures() YIELD name RETURN name")
    assert not found("MATCH (n) WHERE n.note = 'CALL me' RETURN n")
    assert not found("MATCH (n:`CALL`) RETURN n.call")
    assert not found("MATCH (n) RETURN n // CALL later")


def test_backend_lookup_knows_memgraph(monkeypatch):
    monkeypatch.delenv(memgraph_backend.ENV_URI, raising=False)
    assert not memgraph_backend.configured()
    with pytest.raises(backend.BackendError, match=memgraph_backend.ENV_URI):
        memgraph_backend.MemgraphBackend(object()).driver  # noqa: B018


class _FakeSession:
    def __init__(self, log):
        self.log = log

    def run(self, q, **_):
        self.log.append(q)
        return self

    def consume(self):
        return None


def _fake(monkeypatch, users):
    from contextlib import contextmanager
    log: list[str] = []
    b = memgraph_backend.MemgraphBackend(object())

    @contextmanager
    def session(**_):
        yield _FakeSession(log)
    monkeypatch.setattr(b, "_session", session)
    monkeypatch.setattr(b, "_users", lambda: set(users))
    return b, log


def test_privileges_are_rewritten_from_scratch_and_impersonated(monkeypatch):
    monkeypatch.setenv(memgraph_backend.ENV_USER, "svc")
    b, log = _fake(monkeypatch, {"go_shopgraph__sales", "go_shopgraph__gone", "go_othergraph__sales", "svc"})
    b._write_privileges(small_spec(), {"sales": ({"sales"}, {"sales"}), "support": ({"support"}, {"support"})})
    # every user of this graph is dropped, none of another graph's
    assert log[:2] == ["DROP USER go_shopgraph__gone", "DROP USER go_shopgraph__sales"]
    assert not any("othergraph" in q for q in log)
    creates = [q for q in log if q.startswith("CREATE USER")]
    assert [q.split()[2] for q in creates] == ["go_shopgraph__sales", "go_shopgraph__support"]
    assert all("IDENTIFIED BY '" in q and "<random>" not in q for q in creates)
    assert "GRANT READ ON EDGES OF TYPE :ORDERS_CUSTOMER TO go_shopgraph__sales" in log
    assert not any(q.startswith(("DENY", "GRANT ALL")) or "LABELS *" in q for q in log)
    assert log[-1] == "GRANT IMPERSONATE_USER go_shopgraph__sales, go_shopgraph__support TO svc"


def test_apply_stops_when_a_probe_leaks_or_is_refused(monkeypatch):
    from governed_ontology.audit import ProbeResult
    b, _ = _fake(monkeypatch, set())
    monkeypatch.setattr(b, "_run", lambda *a, **k: [{"t": "token"}])
    roles_ = {"sales": ({"sales"}, {"sales"})}
    clean = [ProbeResult("sales", "any_vertex"), ProbeResult("(privileges)", "apply_unfinished", exposed=True)]
    monkeypatch.setattr(memgraph_backend.Neo4jBackend, "audit", lambda self, *a, **k: list(clean))
    monkeypatch.setattr(b, "audit_without_grants", lambda spec: [ProbeResult("(no grant)", "any_vertex")])
    b._verify_grants(small_spec(), roles_)  # its own unrecorded token is not a failure
    assert b._grants == "token"  # probes ran on connections opened under the new privileges
    clean.append(ProbeResult("sales", "bfs", leaked={"7"}))
    with pytest.raises(backend.BackendError, match="failed apply's probes"):
        b._verify_grants(small_spec(), roles_)
    clean[-1] = ProbeResult("sales", "any_edge", denied=True, note="not authorized")
    with pytest.raises(backend.BackendError, match="could not be probed"):
        b._verify_grants(small_spec(), roles_)


def test_drift_lists_users_only(monkeypatch):
    b, _ = _fake(monkeypatch, {"go_shopgraph__sales", "go_shopgraph__old", "go_other__x"})
    monkeypatch.setattr(b, "_roles", lambda spec: {"sales": ({"sales"}, set()), "support": ({"support"}, set())})
    assert b.grant_drift(small_spec()) == ["user go_shopgraph__old: no reader of the spec needs it",
                                           "user go_shopgraph__support: missing, so its role reads nothing (apply again)"]


# ---------------------------------------------------------------- Community (CI)


def _wipe(uri: str) -> None:
    import neo4j
    with neo4j.GraphDatabase.driver(uri, auth=(MEMGRAPH_USER, MEMGRAPH_PASSWORD)) as d:
        d.execute_query("MATCH (n) DETACH DELETE n")
        for r in d.execute_query("SHOW USERS").records:
            if r[0].startswith("go_"):
                d.execute_query(f"DROP USER {r[0]}")


def _use(monkeypatch, uri: str) -> None:
    monkeypatch.setenv(memgraph_backend.ENV_URI, uri)
    monkeypatch.setenv(memgraph_backend.ENV_USER, MEMGRAPH_USER)
    monkeypatch.setenv(memgraph_backend.ENV_PASSWORD, MEMGRAPH_PASSWORD)
    monkeypatch.delenv(memgraph_backend.ENV_DATABASE, raising=False)
    monkeypatch.delenv(neo4j_backend.ENV_URI, raising=False)
    _wipe(uri)


@pytest.fixture
def community(plain_database, memgraph_server, monkeypatch):
    _use(monkeypatch, memgraph_server)
    with db.connect(plain_database) as conn:
        roles(conn)
        yield plain_database, conn, drafted(conn)
    _wipe(memgraph_server)


def _names(b, cypher, role=None):
    import json
    return sorted((json.loads(r[0]) for r in b.query(cypher, ["x"], graph="shopgraph", role=role)), key=json.dumps)


@pytest.mark.integration
def test_community_refuses_apply(community):
    _, conn, spec = community
    b = backend.for_spec(conn, spec)
    assert isinstance(b, memgraph_backend.MemgraphBackend) and b.edition() == "community"
    with pytest.raises(backend.BackendError, match="Memgraph Community has no privileges"):
        b.apply(spec)
    with pytest.raises(backend.BackendError, match="Memgraph Community"):
        b.audit(spec, READERS)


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
    seen = dict(b.readable_labels("shopgraph"))  # as the superuser: every label, none of the closed ones
    assert seen["Customers"] is False and seen["ORDERS_CUSTOMER"] is True and "Customers__closed" not in seen
    assert b.ensure_indexes(spec) == len(spec.labels) and b.ensure_indexes(spec) == 0
    rows = conn.execute("SELECT stats FROM governed_ontology.load_log WHERE graph = 'shopgraph'").fetchall()
    assert len(rows) == 3  # the load log stays in PostgreSQL


@pytest.mark.integration
def test_community_queries_are_read_only_and_current(community):
    dsn, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    with pytest.raises(backend.QueryError, match="as_of and known_at"):
        b.query("MATCH (n) RETURN n", ["n"], graph="shopgraph", as_of="2026-01-01")
    # Memgraph writes in a read session outside an explicit transaction; inside one it refuses
    with pytest.raises(backend.QueryError):
        b.query("CREATE (x:Customers {name: 'Eve'}) RETURN x", ["x"], graph="shopgraph")
    with pytest.raises(backend.QueryError):
        b.query("MATCH (c:Customers) SET c.name = 'Eve' RETURN c", ["x"], graph="shopgraph")
    assert _names(b, "MATCH (c:Customers) RETURN c.name") == ["Ada", "Brook", "Cyd"]
    with pytest.raises(backend.QueryError, match="procedure calls are refused"):
        b.query("CALL mg.procedures() YIELD name RETURN name", ["x"], graph="shopgraph")
    with pytest.raises(backend.QueryError, match="columns"):
        b.query("MATCH (n) RETURN n, n.name", ["n"], graph="shopgraph")
    with pytest.raises(backend.BackendError):
        b.query("MATCH (n) RETURN count(n)", ["n"], graph="shopgraph", role="sales")  # no impersonation
    assert _names(b, "MATCH p = (o:Orders {id: 100})-[*BFS ..2]-(c:Customers) RETURN c.name") == ["Ada"]
    # no store in the spec: found in Memgraph because PostgreSQL has no such graph
    assert isinstance(backend.for_connection(conn, "shopgraph"), memgraph_backend.MemgraphBackend)
    t = Tools(dsn, "shopgraph")
    assert t.store() == "memgraph"
    out = t.query("MATCH (o:Orders)-[e:ORDERS_CUSTOMER]->(c:Customers) RETURN o.id, c, e ORDER BY o.id",
                  ["id", "c", "e"])
    first = out["rows"][0]
    assert first["id"] == 100 and first["c"]["label"] == "Customers" and first["c"]["properties"]["name"] == "Ada"
    assert first["e"]["label"] == "ORDERS_CUSTOMER" and first["e"]["end_id"] == first["c"]["id"]
    with pytest.raises(ToolError, match="as_of"):
        t.query("MATCH (n) RETURN n", as_of="2026-01-01")


@pytest.mark.integration
def test_a_graph_keeps_its_store_and_its_spec_names_it(community):
    _, conn, spec = community
    backend.for_spec(conn, spec).load(conn, spec, T1)
    elsewhere = Spec.from_dict(spec.to_dict() | {"store": "postgres"})
    with pytest.raises(ValueError, match="already exists in the memgraph store, not postgres"):
        backend.for_spec(conn, elsewhere)
    unnamed = spec.to_dict()
    del unnamed["store"]
    unnamed = Spec.from_dict(unnamed)
    b = backend.for_spec(conn, unnamed)
    assert isinstance(b, memgraph_backend.MemgraphBackend)
    with pytest.raises(backend.BackendError, match="must say store: memgraph"):
        b.load(conn, unnamed, T2)


@pytest.mark.integration
def test_the_load_clock_survives_a_lost_load_log_row(community):
    _, conn, spec = community
    b = backend.for_spec(conn, spec)
    b.load(conn, spec, T1)
    b.load(conn, spec, T3)
    conn.execute("DELETE FROM governed_ontology.load_log WHERE as_of = %s", (T3,))
    with pytest.raises(ValueError, match="must be later than the last load 2026-03-01"):
        b.load(conn, spec, T2)
    row = conn.execute("SELECT stats FROM governed_ontology.load_log WHERE graph = 'shopgraph' AND as_of = %s",
                       (T3,)).fetchone()
    assert row is not None and "recovered" in row[0]


@pytest.mark.integration
def test_one_graph_per_memgraph_database(community):
    _, conn, spec = community
    backend.for_spec(conn, spec).load(conn, spec, T1)
    other = Spec.from_dict(spec.to_dict() | {"graph": "othergraph"})
    with pytest.raises(ValueError, match="already holds graph shopgraph"):
        backend.for_spec(conn, other).load(conn, other, T1)


@pytest.mark.integration
def test_metadata_follows_memgraph_readers(community):
    import json
    _, conn, spec = community
    governance.install(conn)
    s = json.dumps(spec.to_dict())
    reads = lambda label, who: conn.execute(  # noqa: E731
        "SELECT governed_ontology.reads_label('shopgraph', %s::jsonb, %s, %s)", (s, label, who)).fetchone()[0]
    assert reads("Customers", "sales_north") and reads("Payments", "finance")
    assert not reads("Payments", "sales_north")


@pytest.mark.integration
def test_commands_not_on_the_memgraph_store_say_so(community):
    dsn, conn, spec = community
    backend.for_spec(conn, spec).load(conn, spec, T1)
    r = CliRunner().invoke(main, ["prune", "--dsn", dsn, "--graph", "shopgraph", "--before", "2026-01-01"])
    assert r.exit_code == 1 and "not available on the memgraph store" in r.output
    with pytest.raises(backend.BackendError, match="snapshot"):
        backend.for_spec(conn, spec).snapshot(spec, T1, "shopcopy")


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
    assert s["store"] == "memgraph" and s["language"] == "cypher" and s["has_past"] is False
    g = d.graph_at()["graph"]
    assert {v["text"] for v in g["vertices"] if v["label"] == "Customers"} == {"Ada", "Brook", "Cyd"} and g["edges"]
    ada = d.search("ADA")["found"][0]
    near = d.neighbours("Customers", ada["key"])["graph"]
    assert {v["label"] for v in near["vertices"]} == {"Customers", "Orders"}
    assert near["edges"][0]["to"] == ["Customers", ada["key"]]
    card = d.node("Customers", ada["key"])
    assert card["vertex"]["properties"]["name"] == "Ada" and card["history"] is None
    assert d.search("x' OR 1=1 //")["found"] == []


# ---------------------------------------------------------------- Enterprise (opt-in, your own licence)

@pytest.fixture
def enterprise(plain_database, memgraph_ee_server, monkeypatch):
    _use(monkeypatch, memgraph_ee_server)
    with db.connect(plain_database) as conn:
        roles(conn)
        spec = drafted(conn)
        b = backend.for_spec(conn, spec)
        b.load(conn, spec, T1)
        b.apply(spec, indexes=True)  # probes every reader before the grants count
        yield conn, spec, b
    _wipe(memgraph_ee_server)


@pytest.mark.integration
def test_enterprise_audit_finds_no_leak(enterprise):
    conn, spec, b = enterprise
    results = b.audit(spec, READERS) + b.audit_without_grants(spec)
    assert results and all(r.ok for r in results), [str(r) for r in results if not r.ok]
    assert not [r for r in results if r.missing], [str(r) for r in results if r.missing]
    assert b.grant_drift(spec) == []
    assert _names(b, "MATCH (c:Customers) RETURN c.name", "sales_north") == ["Ada", "Brook", "Cyd"]
    assert _names(b, "MATCH (n:Payments) RETURN n.id", "sales_north") == []


@pytest.mark.integration
def test_enterprise_hidden_nodes_do_not_show_on_any_path(enterprise):
    conn, spec, b = enterprise
    q = lambda c: _names(b, c, "support")  # noqa: E731  support reads Customers, not Orders
    assert q("MATCH (n:Orders) RETURN count(n)") == [0]
    assert "Orders" not in str(q("MATCH (n) RETURN labels(n)"))
    assert q("MATCH ()-[e]->() RETURN count(e)") == [0] or "ORDERS_CUSTOMER" not in str(q("MATCH ()-[e]->() RETURN type(e)"))
    assert q("MATCH (c:Customers)-[*1..3]-(m:Orders) RETURN count(m)") == [0]
    assert q("MATCH p = (c:Customers)-[*BFS ..3]-(m:Orders) RETURN count(p)") == [0]
    with pytest.raises(backend.BackendError):
        b.query("MATCH (c:Customers) SET c.name = 'Eve' RETURN c", ["x"], graph="shopgraph", role="support")
    conn.execute("UPDATE shop.customers SET email = 'ada@new.example' WHERE id = 1")
    b.load(conn, spec, T2)
    assert q("MATCH (c:Customers__closed) RETURN c.name") == []
