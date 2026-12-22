"""End-to-end against a real PostgreSQL 16 + AGE 1.6 container."""

import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from governed_ontology import audit, db, governance, introspect, loader, snapshot
from governed_ontology.cli import apply_spec
from governed_ontology.spec import RowAcl, Spec, diff

pytestmark = pytest.mark.integration

T1 = datetime(2026, 1, 1, tzinfo=UTC)
T2 = datetime(2026, 2, 1, tzinfo=UTC)
BETWEEN = datetime(2026, 1, 15, tzinfo=UTC)


def drafted(conn) -> tuple[Spec, list[str]]:
    spec, warnings = introspect.draft_spec(introspect.read_tables(conn, "shop"), "shopgraph", "shop")
    spec.labels["Customers"].row_acl = RowAcl(column="region", role="region_{value}")
    spec.approvers = ["ontology_owner"]
    spec.vle_roles = ["graph_admin"]
    for label in spec.labels.values():
        label.readers.append("graph_admin")
    return spec, warnings


def roles(conn) -> None:
    conn.execute("""
      DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_north') THEN
          CREATE ROLE sales_north NOLOGIN IN ROLE sales, region_north; END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'editor') THEN
          CREATE ROLE editor NOLOGIN; END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN
          CREATE ROLE reviewer NOLOGIN IN ROLE ontology_owner; END IF;
      END $$;""")


def ids(conn, role, graph, query, as_of=None):
    with conn.transaction(), db.as_role(conn, role, as_of.isoformat() if as_of else None):
        return [r[0] for r in db.cypher(conn, graph, query, ["x"])]


def names(conn, role, as_of=None, graph="shopgraph"):
    return sorted(str(v).strip('"') for v in ids(conn, role, graph, "MATCH (c:Customers) RETURN c.name", as_of))


@pytest.fixture
def loaded(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        yield conn, spec


def test_init_maps_tables_keys_and_grants(database):
    with db.connect(database) as conn:
        spec, warnings = drafted(conn)
    assert sorted(l.name for l in spec.vertices()) == ["Customers", "Orders", "Payments", "Products", "Reviews"]
    assert sorted(l.name for l in spec.edges()) == ["ORDERS_CUSTOMER", "ORDERS_PRODUCT", "PAYMENTS_ORDER"]
    oc = spec.labels["ORDERS_CUSTOMER"]
    assert (oc.from_label, oc.to_label, oc.from_columns, oc.to_columns) == ("Orders", "Customers", ["id"], ["customer_id"])
    assert spec.labels["Customers"].readers == ["finance", "sales", "support", "graph_admin"]
    assert spec.labels["Payments"].readers == ["finance", "graph_admin"]
    assert any("support can read only columns" in w for w in warnings)


def test_a_link_table_edge_follows_column_order_not_constraint_names(database):
    with db.connect(database) as conn:
        conn.execute("""
          CREATE SCHEMA uni;
          CREATE TABLE uni.courses (id int PRIMARY KEY);
          CREATE TABLE uni.students (id int PRIMARY KEY);
          CREATE TABLE uni.course_students (
            course_id int CONSTRAINT z_course REFERENCES uni.courses,
            student_id int CONSTRAINT a_student REFERENCES uni.students,
            UNIQUE (course_id, student_id))""")
        spec, _ = introspect.draft_spec(introspect.read_tables(conn, "uni"), "unigraph", "uni")
        edge = next(l for l in spec.edges() if l.table == "course_students")
        assert (edge.from_label, edge.to_label) == ("Courses", "Students")


def test_grants_drift(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        spec, _ = introspect.draft_spec(tables, "shopgraph", "shop")
        assert introspect.readers_drift(spec, tables) == []
        spec.labels["Payments"].readers.append("sales")
        drift = introspect.readers_drift(spec, introspect.read_tables(conn, "shop"))
    assert drift == ["Payments: readers ['sales'] cannot read source table payments"]


def test_label_and_row_level_access(loaded):
    conn, _ = loaded
    assert names(conn, "sales") == []                       # no region role: customers hidden
    assert names(conn, "sales_north") == ["Ada", "Cyd"]     # region_north only
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # no grant on the Orders label
        ids(conn, "support", "shopgraph", "MATCH (o:Orders) RETURN o")
    # an edge to a hidden customer is hidden too
    assert ids(conn, "sales", "shopgraph", "MATCH (o)-[e:ORDERS_CUSTOMER]->(c) RETURN e") == []
    assert len(ids(conn, "sales_north", "shopgraph", "MATCH (o)-[e:ORDERS_CUSTOMER]->(c) RETURN e")) == 2


def test_unlabeled_match_respects_label_grants(loaded):
    conn, _ = loaded
    got = ids(conn, "support", "shopgraph", "MATCH (n) RETURN label(n)")
    assert {str(x).strip('"') for x in got} <= {"Customers", "Products", "Reviews"}


def test_variable_length_paths_are_denied_for_untrusted_roles(loaded):
    conn, _ = loaded
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        ids(conn, "sales_north", "shopgraph", "MATCH ()-[*1..2]->(m) RETURN m")
    assert len(ids(conn, "graph_admin", "shopgraph", "MATCH ()-[*1..2]->(m) RETURN m")) > 0


def test_global_graph_stats_are_denied_for_untrusted_roles(loaded):
    conn, _ = loaded
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with conn.transaction(), db.as_role(conn, "sales_north"):
            conn.execute("SELECT ag_catalog.age_graph_stats('\"shopgraph\"'::ag_catalog.agtype)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        ids(conn, "sales_north", "shopgraph", "MATCH (n:Customers) RETURN vertex_stats(n)")


def test_audit_finds_no_leak_with_policy(loaded):
    conn, spec = loaded
    results = audit.run(conn, spec, ["sales", "sales_north", "support", "finance"], T2)
    assert all(r.ok for r in results), [str(r) for r in results if not r.ok]
    assert any(r.denied and r.probe == "var_length" for r in results)


def test_audit_catches_a_missing_parent_policy(loaded):
    conn, spec = loaded
    conn.execute("ALTER TABLE shopgraph._ag_label_vertex DISABLE ROW LEVEL SECURITY")
    results = audit.run(conn, spec, ["sales"], T2)
    leaks = {r.probe for r in results if not r.ok}
    assert "any_vertex" in leaks


def test_a_role_without_grants_sees_nothing_and_is_not_left_behind(loaded):
    conn, spec = loaded
    results = audit.run_without_grants(conn, spec, T2)
    assert results and all(r.role == audit.NO_GRANT for r in results)
    assert all(r.ok and not r.skipped for r in results), [str(r) for r in results]
    assert all(r.denied or not r.missing for r in results)
    left = conn.execute("SELECT count(*) FROM pg_roles WHERE rolname LIKE 'governed_ontology_audit_%'").fetchone()[0]
    assert left == 0


def test_the_no_grant_probe_catches_a_label_opened_to_public(loaded):
    conn, spec = loaded
    conn.execute("GRANT USAGE ON SCHEMA ag_catalog, shopgraph TO PUBLIC")
    conn.execute('GRANT SELECT ON shopgraph."Products" TO PUBLIC')
    conn.execute('ALTER TABLE shopgraph."Products" DISABLE ROW LEVEL SECURITY')
    leaks = {r.probe for r in audit.run_without_grants(conn, spec, T2) if not r.ok}
    assert "label:Products" in leaks


def test_the_no_grant_probe_catches_graph_stats_opened_to_public(loaded):
    conn, spec = loaded
    conn.execute("GRANT USAGE ON SCHEMA ag_catalog, shopgraph TO PUBLIC")
    conn.execute("GRANT EXECUTE ON FUNCTION ag_catalog.age_graph_stats(ag_catalog.agtype) TO PUBLIC")
    res = audit.run_without_grants(conn, spec, T2)
    leaks = [r for r in res if not r.ok]
    assert [r.probe for r in leaks] == ["graph_stats"]


def test_the_no_grant_probe_works_for_a_login_that_is_not_superuser(loaded, database):
    conn, spec = loaded
    conn.execute("""DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auditor') THEN
          CREATE ROLE auditor LOGIN PASSWORD 'auditor' CREATEROLE BYPASSRLS; END IF; END $$""")
    conn.execute("GRANT USAGE ON SCHEMA ag_catalog, shopgraph TO auditor")
    conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA shopgraph TO auditor")
    host = database.split("@", 1)[1]
    with db.connect(f"postgresql://auditor:auditor@{host}") as c:
        results = audit.run_without_grants(c, spec, T2)
    assert results and not any(r.skipped for r in results), [str(r) for r in results]
    assert all(r.ok for r in results), [str(r) for r in results]
    assert not any("set role" in r.note for r in results)


def test_point_in_time(loaded):
    conn, spec = loaded
    conn.execute("UPDATE shop.customers SET name = 'Ada L.' WHERE id = 1")
    conn.execute("DELETE FROM shop.orders WHERE id = 102")
    stats = loader.load(conn, conn, spec, T2)
    assert stats.created["Customers"] == 1 and stats.closed["Customers"] == 1
    assert stats.closed["Orders"] == 1

    assert names(conn, "sales_north", BETWEEN) == ["Ada", "Cyd"]
    assert names(conn, "sales_north", T2) == ["Ada L.", "Cyd"]
    assert names(conn, "sales_north") == ["Ada L.", "Cyd"]  # default: now
    assert len(ids(conn, "sales", "shopgraph", "MATCH (o:Orders) RETURN o", BETWEEN)) == 3
    assert len(ids(conn, "sales", "shopgraph", "MATCH (o:Orders) RETURN o", T2)) == 2

    # the order of the renamed customer points at the version valid at each time
    q = "MATCH (o:Orders {id: 100})-[:ORDERS_CUSTOMER]->(c) RETURN c.name"
    assert [str(x) for x in ids(conn, "sales_north", "shopgraph", q, BETWEEN)] == ['"Ada"']
    assert [str(x) for x in ids(conn, "sales_north", "shopgraph", q, T2)] == ['"Ada L."']
    assert all(r.ok for r in audit.run(conn, spec, ["sales_north"], BETWEEN))

    with pytest.raises(ValueError, match="later than the last load"):
        loader.load(conn, conn, spec, BETWEEN)


def test_unchanged_load_creates_nothing(loaded):
    conn, spec = loaded
    stats = loader.load(conn, conn, spec, T2)
    assert stats.created == {} and stats.closed == {}


def test_load_counts_null_keys_apart_from_dangling_ones(loaded):
    conn, spec = loaded
    conn.execute("ALTER TABLE shop.orders ALTER customer_id DROP NOT NULL")
    conn.execute("ALTER TABLE shop.payments DROP CONSTRAINT payments_order_id_fkey")
    conn.execute("INSERT INTO shop.orders VALUES (103, NULL, 10, 1)")
    conn.execute("INSERT INTO shop.payments VALUES (1002, 999, '0000')")
    stats = loader.load(conn, conn, spec, T2)
    assert stats.no_relation == {"ORDERS_CUSTOMER": 1}
    assert stats.dangling_edges == {"PAYMENTS_ORDER": 1}
    assert stats.created.get("ORDERS_PRODUCT") == 1



def test_a_renamed_label_keeps_its_rows_ids_and_history(loaded, database):
    conn, spec = loaded
    before = sorted(r[0] for r in conn.execute('SELECT id::text FROM shopgraph."Customers"'))
    v2 = Spec.from_dict(spec.to_dict())
    v2.version = 2
    customer = v2.labels.pop("Customers")
    customer.name, customer.renamed_from = "Customer", "Customers"
    placed = v2.labels.pop("ORDERS_CUSTOMER")
    placed.name, placed.renamed_from, placed.to_label = "PLACED_BY", "ORDERS_CUSTOMER", "Customer"
    v2.labels.update({"Customer": customer, "PLACED_BY": placed})
    v2.validate()
    assert [str(c) for c in diff(spec, v2)] == [
        "renamed  Customer: from Customers, history kept", "renamed  PLACED_BY: from ORDERS_CUSTOMER, history kept"]
    apply_spec(conn, v2)
    apply_spec(conn, v2)  # renamed_from left in the spec: applying again changes nothing
    assert sorted(r[0] for r in conn.execute('SELECT id::text FROM shopgraph."Customer"')) == before

    conn.execute("INSERT INTO shop.customers VALUES (4, 'Dee', 'north', NULL)")
    stats = loader.load(conn, conn, v2, T2)
    assert stats.created == {"Customer": 1} and stats.closed == {} and not stats.retired

    def north(at, label="Customer"):
        return sorted(str(v).strip('"') for v in ids(conn, "sales_north", "shopgraph",
                                                    f"MATCH (c:{label}) RETURN c.name", at))
    assert north(BETWEEN) == ["Ada", "Cyd"]  # history from before the rename, under the new name
    assert north(None) == ["Ada", "Cyd", "Dee"] and north(None, "Customers") == []
    placed_by = ids(conn, "sales_north", "shopgraph", "MATCH (o)-[:PLACED_BY]->(c:Customer) RETURN o.id", BETWEEN)
    assert sorted(int(str(x)) for x in placed_by) == [100, 102]
    # a session that knew the old name sees the new one
    with db.connect(database) as other, other.transaction():
        assert db.cypher(other, "shopgraph", "MATCH (c:Customer) RETURN count(c)", ["x"])[0][0] == "4"
        assert db.cypher(other, "shopgraph", "CREATE (c:Customer {id: 9}) RETURN label(c)", ["x"])[0][0] == '"Customer"'



def test_valid_from_takes_each_rows_change_time_from_the_source(database):
    with db.connect(database) as conn:
        roles(conn)
        for t in ("customers", "orders"):
            conn.execute(f"ALTER TABLE shop.{t} ADD COLUMN updated_at timestamptz")
            conn.execute(f"UPDATE shop.{t} SET updated_at = '2025-12-01Z'")
        spec, _ = drafted(conn)
        for name in ("Customers", "Orders", "ORDERS_CUSTOMER"):
            spec.labels[name].valid_from = "updated_at"
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        dec = datetime(2025, 12, 15, tzinfo=UTC)
        assert names(conn, "sales_north", dec) == ["Ada", "Cyd"]  # valid since December, not since the load

        conn.execute("UPDATE shop.customers SET name = 'Ada L', updated_at = '2026-01-10Z' WHERE id = 1")
        conn.execute("UPDATE shop.customers SET name = 'Brook B', updated_at = NULL WHERE id = 2")
        conn.execute("UPDATE shop.customers SET name = 'Cyd C', updated_at = '2027-01-01Z' WHERE id = 3")
        stats = loader.load(conn, conn, spec, T2)
        assert stats.valid_from_fallback == {"Customers": 2}
        jan12, jan5 = datetime(2026, 1, 12, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
        assert names(conn, "sales_north", jan5) == ["Ada", "Cyd"]
        assert names(conn, "sales_north", jan12) == ["Ada L", "Cyd"]  # changed on the 10th, loaded on Feb 1
        assert names(conn, "sales_north", T2) == ["Ada L", "Cyd C"]  # a future change time starts at the load
        # the edge to the new version of Ada starts with it, so the order stays connected on the 12th
        placed = ids(conn, "sales_north", "shopgraph",
                     "MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c:Customers {id: 1}) RETURN c.name", jan12)
        assert [str(x).strip('"') for x in placed] == ["Ada L"]
        assert json.loads(conn.execute("SELECT stats::text FROM governed_ontology.load_log ORDER BY as_of DESC LIMIT 1")
                          .fetchone()[0])["valid_from_fallback"] == {"Customers": 2}



def test_prune_deletes_ended_versions_and_the_edges_into_them(loaded):
    from governed_ontology import prune
    conn, spec = loaded
    conn.execute("UPDATE shop.customers SET name = 'Ada L' WHERE id = 1")
    loader.load(conn, conn, spec, T2)
    T3 = T2 + timedelta(days=1)
    total = lambda t: conn.execute(f'SELECT count(*) FROM shopgraph."{t}"').fetchone()[0]  # noqa: E731
    before = {t: total(t) for t in ("Customers", "ORDERS_CUSTOMER", "Orders")}
    dry = prune.prune(conn, "shopgraph", T3)
    assert dry == {"Customers": 1, "ORDERS_CUSTOMER": 1}  # Ada's first version and the edge to it
    assert {t: total(t) for t in before} == before  # counting deletes nothing
    assert prune.prune(conn, "shopgraph", T3, apply=True) == dry
    assert total("Customers") == before["Customers"] - 1 and total("Orders") == before["Orders"]
    assert names(conn, "sales_north", BETWEEN) == ["Cyd"]  # January's Ada is gone
    assert names(conn, "sales_north") == ["Ada L", "Cyd"]
    assert prune.prune(conn, "shopgraph", T3) == {}
    from governed_ontology import status
    assert any("were pruned" in n for n in status.check(conn, "shopgraph").notes)



def _with_updated_at(conn):
    roles(conn)
    for t in ("customers", "orders"):
        conn.execute(f"ALTER TABLE shop.{t} ADD COLUMN updated_at timestamptz")
        conn.execute(f"UPDATE shop.{t} SET updated_at = '2025-12-01Z'")
    spec, _ = drafted(conn)
    for name in ("Customers", "Orders", "ORDERS_CUSTOMER"):
        spec.labels[name].valid_from = "updated_at"
    apply_spec(conn, spec)
    return spec


def test_a_restored_row_does_not_overlap_its_own_history(database):
    with db.connect(database) as conn:
        spec = _with_updated_at(conn)
        loader.load(conn, conn, spec, T1)
        conn.execute("ALTER TABLE shop.orders DROP CONSTRAINT orders_customer_id_fkey")
        saved = conn.execute("SELECT * FROM shop.customers WHERE id = 1").fetchone()
        conn.execute("DELETE FROM shop.customers WHERE id = 1")
        loader.load(conn, conn, spec, T2)  # Ada ends at T2
        conn.execute("INSERT INTO shop.customers VALUES (%s, %s, %s, %s, %s)", saved)  # restored, updated_at December
        stats = loader.load(conn, conn, spec, T2 + timedelta(days=10))
        assert stats.valid_from_fallback.get("Customers") == 1
        assert names(conn, "sales_north", BETWEEN) == ["Ada", "Cyd"]  # one Ada, not two
        assert names(conn, "sales_north", T2 + timedelta(days=5)) == ["Cyd"]
        assert names(conn, "sales_north", T2 + timedelta(days=10)) == ["Ada", "Cyd"]


def test_a_back_dated_change_keeps_a_later_edge_connected(database):
    with db.connect(database) as conn:
        spec = _with_updated_at(conn)
        loader.load(conn, conn, spec, T1)
        jan20 = datetime(2026, 1, 20, tzinfo=UTC)
        conn.execute("INSERT INTO shop.orders VALUES (103, 1, 10, 1, '2026-01-20Z')")
        loader.load(conn, conn, spec, jan20)
        conn.execute("UPDATE shop.customers SET name = 'Ada L', updated_at = '2026-01-10Z' WHERE id = 1")
        loader.load(conn, conn, spec, T2)

        def placed(at):
            return [str(x).strip('"') for x in ids(conn, "sales_north", "shopgraph",
                    "MATCH (o:Orders {id: 103})-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name", at)]
        assert placed(datetime(2026, 1, 21, tzinfo=UTC)) == ["Ada L"]  # Ada L since the 10th, the order since the 20th
        assert placed(datetime(2026, 1, 19, tzinfo=UTC)) == []
        assert placed(T2) == ["Ada L"]


def test_a_load_that_read_an_older_applied_version_is_refused(database):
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
        loader.load(conn, conn, spec, T1, ontology_version=1)
        conn.execute("INSERT INTO governed_ontology.apply_log (graph, version) VALUES ('shopgraph', 2)")
        with pytest.raises(ValueError, match="v2 was applied after this load read v1"):
            loader.load(conn, conn, spec, T2, ontology_version=1)


def test_load_without_a_time_uses_the_database_clock(database, monkeypatch):
    """A client clock ahead of the database must not put just-loaded rows in the database's future."""
    class Ahead(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=1)
    monkeypatch.setattr(loader, "datetime", Ahead)
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec)
        assert names(conn, "sales_north") == ["Ada", "Cyd"]


def test_load_after_a_load_stamped_ahead_of_the_database_clock_says_so(loaded):
    conn, spec = loaded
    loader.load(conn, conn, spec, datetime.now(UTC) + timedelta(hours=1))  # as an old client clock might have
    with pytest.raises(ValueError, match="later than the database clock"):
        loader.load(conn, conn, spec)


def test_snapshot_for_path_queries(loaded):
    conn, spec = loaded
    conn.execute("DELETE FROM shop.orders WHERE id = 102")
    loader.load(conn, conn, spec, T2)
    snapshot.snapshot(conn, spec, BETWEEN, "shop_jan")
    assert len(ids(conn, "sales", "shop_jan", "MATCH (o:Orders) RETURN o")) == 3
    paths = ids(conn, "graph_admin", "shop_jan", "MATCH (:Orders)-[*1]->(m) RETURN m")
    # VLE skips RLS while walking, but the end vertex is still row-filtered:
    # graph_admin has no region role, so only the 3 product ends remain
    assert len(paths) == 3
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        ids(conn, "sales", "shop_jan", "MATCH ()-[*1]->(m) RETURN m")


def test_governance_flow(database):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        conn.execute("GRANT CREATE ON SCHEMA public TO editor")

        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        assert governance.status(conn, "shopgraph", 1) == "review"

        with pytest.raises(governance.GovernanceError, match="proposer cannot approve"):
            with conn.transaction(), db.as_role(conn, "editor"):
                governance.approve(conn, "shopgraph", 1)
        with pytest.raises(governance.GovernanceError, match="not an approver"):
            with conn.transaction(), db.as_role(conn, "sales"):
                governance.approve(conn, "shopgraph", 1)
        with pytest.raises(governance.GovernanceError, match="not newer"):
            with conn.transaction(), db.as_role(conn, "editor"):
                governance.propose(conn, spec)
        # a client cannot forge the proposer or mark its own version certified
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction(), db.as_role(conn, "editor"):
                conn.execute("UPDATE governed_ontology.ontology_version SET status = 'certified'")

        with conn.transaction(), db.as_role(conn, "reviewer"):
            assert governance.approve(conn, "shopgraph", 1, "looks right") == "certified"

        v1 = governance.certified_to_apply(conn, "shopgraph")
        apply_spec(conn, v1)
        governance.record_apply(conn, v1)
        with pytest.raises(governance.GovernanceError, match="already applied"):
            governance.certified_to_apply(conn, "shopgraph")

        v2 = Spec.from_dict(spec.to_dict())
        v2.version = 2
        v2.labels["Payments"].readers.append("sales")
        changes = diff(v1, v2)
        assert [c.widens_access for c in changes] == [True]
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, v2)
        with pytest.raises(governance.GovernanceError, match="no certified|already applied"):
            governance.certified_to_apply(conn, "shopgraph")  # v1 applied, v2 under review
        with conn.transaction(), db.as_role(conn, "reviewer"):
            governance.approve(conn, "shopgraph", 2)
        assert [v["status"] for v in governance.versions(conn, "shopgraph")] == ["superseded", "certified"]
        assert governance.certified_to_apply(conn, "shopgraph").version == 2


def test_search_path_shadowing_cannot_bypass_row_acl(loaded):
    """A role that owns a schema must not fool the policy helpers by shadowing catalog functions."""
    conn, _ = loaded
    conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mallory') THEN "
                 "CREATE ROLE mallory NOLOGIN IN ROLE sales; END IF; END $$")
    conn.execute("CREATE SCHEMA IF NOT EXISTS evil AUTHORIZATION mallory")
    with conn.transaction(), db.as_role(conn, "mallory"):
        conn.execute("CREATE FUNCTION evil.pg_has_role(name, oid, text) RETURNS boolean "
                     "LANGUAGE sql AS 'SELECT true'")
        conn.execute("CREATE FUNCTION evil.nullif(text, text) RETURNS text LANGUAGE sql AS 'SELECT NULL::text'")
        conn.execute("SET LOCAL search_path = evil, pg_catalog, ag_catalog")
        got = db.cypher(conn, "shopgraph", "MATCH (c:Customers) RETURN c.name", ["x"])
    assert got == []


def test_an_error_in_a_reader_where_clause_cannot_reveal_a_hidden_row(loaded):
    """The row policy runs before the reader's own filter, so a filter that fails on a hidden value never sees it."""
    conn, _ = loaded
    fail_on = "WHERE 1 / (CASE WHEN c.name = '{}' THEN 0 ELSE 1 END) = 1"
    for query in ("MATCH (c:Customers) {} RETURN c.name", "MATCH (c) {} RETURN c.name",
                  "MATCH (o)-[e]->(c) {} RETURN e"):
        ids(conn, "sales_north", "shopgraph", query.format(fail_on.format("Brook")))  # Brook: region south
    with pytest.raises(psycopg.errors.DivisionByZero):  # the same filter fails on a row the role can see
        ids(conn, "sales_north", "shopgraph", "MATCH (c:Customers) {} RETURN c.name".format(fail_on.format("Ada")))


def test_search_path_shadowing_cannot_forge_an_approval(database):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mallory') THEN "
                     "CREATE ROLE mallory NOLOGIN; END IF; END $$")
        conn.execute("CREATE SCHEMA IF NOT EXISTS evil AUTHORIZATION mallory")
        with pytest.raises(governance.GovernanceError, match="not an approver"):
            with conn.transaction(), db.as_role(conn, "mallory"):
                conn.execute("CREATE FUNCTION evil.pg_has_role(name, oid, text) RETURNS boolean "
                             "LANGUAGE sql AS 'SELECT true'")
                conn.execute("SET LOCAL search_path = evil, pg_catalog")
                governance.approve(conn, "shopgraph", 1)
        assert governance.status(conn, "shopgraph", 1) == "review"


def test_direct_login_without_superuser_load(loaded, database):
    conn, _ = loaded
    conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nina') THEN "
                 "CREATE ROLE nina LOGIN PASSWORD 'nina' IN ROLE sales, region_north; END IF; END $$")
    host = database.split("@", 1)[1]
    with db.connect(f"postgresql://nina:nina@{host}") as reader:
        got = db.cypher(reader, "shopgraph", "MATCH (c:Customers) RETURN c.name", ["x"])
        assert sorted(str(r[0]) for r in got) == ['"Ada"', '"Cyd"']
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.cypher(reader, "shopgraph", "MATCH (o:Payments) RETURN o", ["x"])


def test_known_at_shows_the_graph_before_a_later_load(loaded):
    """Transaction time (#5): what the graph held at a past moment, whatever later loads changed."""
    conn, spec = loaded
    clock = lambda: conn.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
    after_first = clock()
    conn.execute("UPDATE shop.customers SET name = 'Ada L.' WHERE id = 1")
    loader.load(conn, conn, spec, T2)

    def seen(known_at, as_of=None):
        with conn.transaction(), db.as_role(conn, "sales_north", as_of, known_at):
            return sorted(str(r[0]).strip('"') for r in
                          db.cypher(conn, "shopgraph", "MATCH (c:Customers) RETURN c.name", ["x"]))

    # before the second load ran, the first load's names were open, even for a valid time after T2
    assert seen(after_first, as_of=T2.isoformat()) == ["Ada", "Cyd"]
    assert seen(after_first) == ["Ada", "Cyd"]  # as_of defaults to known_at
    assert seen(clock(), as_of=T2.isoformat()) == ["Ada L.", "Cyd"]
    assert seen("2000-01-01T00:00:00+00:00", as_of=T2.isoformat()) == []  # nothing was loaded yet
    assert names(conn, "sales_north", T2) == ["Ada L.", "Cyd"]  # valid time alone is unchanged
    closed = conn.execute(
        "SELECT count(*) FROM shopgraph.\"Customers\" WHERE governed_ontology.prop(properties, '_closed_at') IS NOT NULL"
    ).fetchone()[0]
    assert closed == 1


def test_renamed_from_refuses_when_both_names_exist(loaded):
    conn, spec = loaded
    v2 = Spec.from_dict(spec.to_dict())
    v2.version = 2
    v2.labels["Products"].renamed_from = "Payments"  # both labels exist in the graph
    v2.labels.pop("Payments"), v2.labels.pop("PAYMENTS_ORDER")
    with pytest.raises(ValueError, match="has both Payments and Products"):
        apply_spec(conn, v2)


def test_loads_in_small_chunks_match_one_statement_per_chunk(database, monkeypatch):
    """Chunk boundaries inside a label change nothing: versions, ids and edges come out the same."""
    monkeypatch.setattr(loader, "CHUNK", 2)
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        first = loader.load(conn, conn, spec, T1)
        assert first.created["Customers"] == 3 and first.created["ORDERS_CUSTOMER"] == 3
        conn.execute("UPDATE shop.customers SET name = name || '!' ")
        conn.execute("DELETE FROM shop.reviews WHERE id IN (1, 2, 3)")
        again = loader.load(conn, conn, spec, T2)
        assert again.closed["Customers"] == 3 and again.created["Customers"] == 3
        assert again.closed["ORDERS_CUSTOMER"] == 3 and again.created["ORDERS_CUSTOMER"] == 3  # moved with the ends
        assert names(conn, "sales_north", BETWEEN) == ["Ada", "Cyd"]
        assert names(conn, "sales_north") == ["Ada!", "Cyd!"]
        assert len(ids(conn, "sales_north", "shopgraph", "MATCH (o)-[e:ORDERS_CUSTOMER]->(c) RETURN e")) == 2


def test_a_jsonb_column_loads_as_structure_and_reloads_unchanged(database):
    with db.connect(database) as conn:
        roles(conn)
        conn.execute("ALTER TABLE shop.customers ADD COLUMN tags jsonb")
        conn.execute("""UPDATE shop.customers SET tags = '{"tier": "gold", "seen": [1, 2]}'""")
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        assert "tags" in spec.labels["Customers"].properties
        rows = db.cypher(conn, "shopgraph", "MATCH (c:Customers) RETURN c.tags.seen[1]", ["x"])
        assert {str(r[0]) for r in rows} == {"2"}  # a list, not the repr string
        stats = loader.load(conn, conn, spec, T2)
        assert stats.created == {} and stats.closed == {}


def inheriting_spec(conn) -> Spec:
    """The shop with each order taking its customer's row ACL through ORDERS_CUSTOMER."""
    spec, _ = drafted(conn)
    spec.labels["Orders"].row_acl = RowAcl(from_edge="ORDERS_CUSTOMER")
    spec.validate()
    return spec


def order_ids(conn, role, as_of=None):
    return sorted(int(str(x)) for x in ids(conn, role, "shopgraph", "MATCH (o:Orders) RETURN o.id", as_of))


def test_row_acl_from_hides_rows_whose_parent_is_hidden(database):
    with db.connect(database) as conn:
        roles(conn)
        spec = inheriting_spec(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        assert order_ids(conn, "sales_north") == [100, 102]   # Ada's and Cyd's: north customers
        assert order_ids(conn, "sales") == []                  # no region role, no orders
        assert order_ids(conn, "finance") == []
        results = audit.run(conn, spec, ["sales", "sales_north", "support", "finance"], T1 + timedelta(days=1))
        assert all(r.ok for r in results), [str(r) for r in results if not r.ok]


def test_a_parent_moving_changes_the_childs_access_from_then_on(database):
    with db.connect(database) as conn:
        roles(conn)
        spec = inheriting_spec(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")   # Cyd moves
        stats = loader.load(conn, conn, spec, T2)
        assert stats.created.get("Orders") == 1                  # order 102 gets a new version
        assert order_ids(conn, "sales_north", BETWEEN) == [100]  # past rows need the access of then and now
        assert order_ids(conn, "sales_north", T2) == [100]
        conn.execute("UPDATE shop.customers SET region = 'west' WHERE id = 1")    # a region no reader holds
        loader.load(conn, conn, spec, T2 + timedelta(days=1))
        assert order_ids(conn, "sales_north") == []
        results = audit.run(conn, spec, ["sales", "sales_north", "finance"])
        assert all(r.ok for r in results), [str(r) for r in results if not r.ok]


def test_audit_judges_an_inherited_row_by_its_parent_not_its_own_acl(database):
    with db.connect(database) as conn:
        roles(conn)
        spec = inheriting_spec(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        # forge Brook's order (south) open to the north
        for gid, props in conn.execute('SELECT id, properties::text FROM shopgraph."Orders"').fetchall():
            p = db.loads(props)
            if p.get("id") == 101:
                conn.execute('UPDATE shopgraph."Orders" SET properties = %s::ag_catalog.agtype '
                             'WHERE id OPERATOR(ag_catalog.=) %s::ag_catalog.graphid',
                             (db.dumps(dict(p, _acl="region_north")), str(gid)))
        assert order_ids(conn, "sales_north") == [100, 101, 102]
        results = audit.run(conn, spec, ["sales_north"], T1 + timedelta(days=1))
        assert any(r.leaked for r in results if "Orders" in r.probe), [str(r) for r in results]
