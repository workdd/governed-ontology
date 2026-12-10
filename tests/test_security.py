"""Policy changes must take access away, not only give it.

Each test reproduces one finding of an outside review: a role removed from
vle_roles, a label removed from the spec, a row without an ACL value, a
proposal that names its own approvers, and an apply that half commits.
"""

import psycopg
import pytest
from click.testing import CliRunner

from governed_ontology import cli, db, governance, loader
from governed_ontology.cli import apply_spec
from governed_ontology.spec import Spec

from test_e2e import T1, T2, drafted, ids, names, roles

pytestmark = pytest.mark.integration


def can_run_vle(conn, role) -> bool:
    return conn.execute(
        "SELECT bool_or(has_function_privilege(%s, p.oid, 'EXECUTE')) FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'ag_catalog' AND p.proname = 'age_vle'",
        (role,),
    ).fetchone()[0]


def test_removing_a_role_from_vle_roles_revokes_it(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        spec.vle_roles = ["graph_admin", "sales"]
        apply_spec(conn, spec)
        assert can_run_vle(conn, "sales") and can_run_vle(conn, "graph_admin")

        spec.vle_roles = ["graph_admin"]
        apply_spec(conn, spec)
        assert not can_run_vle(conn, "sales")
        assert can_run_vle(conn, "graph_admin")
        assert not can_run_vle(conn, "support")  # never granted, PUBLIC revoked


def test_a_grant_made_by_hand_outside_any_spec_is_revoked(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        conn.execute("""DO $$ DECLARE f regprocedure; BEGIN
          FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                   WHERE n.nspname = 'ag_catalog' AND p.proname = 'age_vle'
          LOOP EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO support', f); END LOOP; END $$""")
        assert can_run_vle(conn, "support")
        apply_spec(conn, spec)
        assert not can_run_vle(conn, "support")


def test_label_removed_from_the_spec_is_retired(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        assert len(ids(conn, "sales", "shopgraph", "MATCH (r:Reviews) RETURN r")) == 4

        v2 = Spec.from_dict(spec.to_dict())
        v2.version = 2
        del v2.labels["Reviews"]
        apply_spec(conn, v2)
        grantees = conn.execute(
            "SELECT grantee FROM information_schema.role_table_grants "
            "WHERE table_schema = 'shopgraph' AND table_name = 'Reviews' AND privilege_type = 'SELECT' "
            "AND grantee <> 'postgres'").fetchall()
        assert grantees == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ids(conn, "sales", "shopgraph", "MATCH (r:Reviews) RETURN r")
        # nor through the vertex parent table: an unlabelled match does not find them either
        everything = ids(conn, "graph_admin", "shopgraph", "MATCH (n) RETURN label(n)")
        assert '"Reviews"' not in [str(x) for x in everything]


def test_row_without_acl_value_is_hidden_unless_the_spec_opts_in(database):
    with db.connect(database) as conn:
        roles(conn)
        conn.execute("ALTER TABLE shop.customers ALTER COLUMN region DROP NOT NULL")
        conn.execute("INSERT INTO shop.customers VALUES (4, 'Dee', NULL, NULL)")
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        assert names(conn, "sales_north") == ["Ada", "Cyd"]
        assert "Dee" not in names(conn, "graph_admin")

        spec.labels["Customers"].row_acl.if_missing = "readers"
        loader.load(conn, conn, spec, T2)
        assert names(conn, "sales_north") == ["Ada", "Cyd", "Dee"]


def test_a_proposal_cannot_choose_its_own_approvers(database):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'accomplice') THEN "
                     "CREATE ROLE accomplice NOLOGIN; END IF; END $$")
        spec, _ = drafted(conn)
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            governance.approve(conn, "shopgraph", 1)

        v2 = Spec.from_dict(spec.to_dict())
        v2.version = 2
        v2.approvers = ["accomplice"]  # the editor tries to name a friendly approver
        v2.labels["Payments"].readers.append("sales")
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, v2)
        with pytest.raises(governance.GovernanceError, match="not an approver"):
            with conn.transaction(), db.as_role(conn, "accomplice"):
                governance.approve(conn, "shopgraph", 2)
        # the approvers of the version in force decide, and the change of approvers with it
        with conn.transaction(), db.as_role(conn, "reviewer"):
            assert governance.approve(conn, "shopgraph", 2) == "certified"


def test_a_proposal_cannot_lower_min_approvals(database):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer2') THEN "
                     "CREATE ROLE reviewer2 NOLOGIN IN ROLE ontology_owner; END IF; END $$")
        spec, _ = drafted(conn)
        spec.min_approvals = 2
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        for r in ("reviewer", "reviewer2"):
            with conn.transaction(), db.as_role(conn, r):
                governance.approve(conn, "shopgraph", 1)
        v2 = Spec.from_dict(spec.to_dict())
        v2.version, v2.min_approvals = 2, 1
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, v2)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            assert governance.approve(conn, "shopgraph", 2) == "review"
        with conn.transaction(), db.as_role(conn, "reviewer2"):
            assert governance.approve(conn, "shopgraph", 2) == "certified"


def test_apply_commits_policy_and_log_together(database, monkeypatch):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        spec.labels["Payments"].readers = ["finance"]
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            governance.approve(conn, "shopgraph", 1)

    def boom(conn, spec):
        raise psycopg.errors.InsufficientPrivilege("apply_log write failed")

    monkeypatch.setattr(governance, "record_apply", boom)
    result = CliRunner().invoke(cli.main, ["apply", "--dsn", database, "--graph", "shopgraph"])
    assert result.exit_code != 0
    with db.connect(database) as conn:
        # nothing of the policy stayed: no graph, no grant, no log row
        assert conn.execute("SELECT count(*) FROM ag_catalog.ag_graph WHERE name = 'shopgraph'").fetchone()[0] == 0
        assert governance.applied_version(conn, "shopgraph") is None

    monkeypatch.undo()
    result = CliRunner().invoke(cli.main, ["apply", "--dsn", database, "--graph", "shopgraph"])
    assert result.exit_code == 0, result.output
    with db.connect(database) as conn:
        assert governance.applied_version(conn, "shopgraph") == 1


def test_audit_expects_from_the_spec_not_from_the_database(database):
    from governed_ontology import audit
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        assert audit.grant_drift(conn, spec) == []
        assert all(r.ok for r in audit.run(conn, spec, ["sales_north", "support"]))

        # a grant nobody approved: the policy now lets support read Payments
        conn.execute('GRANT SELECT ON shopgraph."Payments" TO support')
        assert any("Payments" in d and "support" in d for d in audit.grant_drift(conn, spec))
        leaks = [r for r in audit.run(conn, spec, ["support"]) if not r.ok]
        assert any(r.probe == "label:Payments" for r in leaks)
        conn.execute('REVOKE SELECT ON shopgraph."Payments" FROM support')

        # a row whose ACL was written wrong: open to every reader
        conn.execute("""UPDATE shopgraph."Customers" SET properties = ag_catalog.agtype_build_map(
                          'id', 2, 'name', 'Brook', 'region', 'south')
                        WHERE ag_catalog.agtype_access_operator(properties, '"name"') = '"Brook"'""")
        leaks = [r for r in audit.run(conn, spec, ["sales_north"]) if not r.ok]
        assert any(r.probe == "label:Customers" for r in leaks)


def test_empty_spec_retires_every_label(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        empty = Spec.from_dict(spec.to_dict())
        empty.version, empty.labels = 2, {}
        apply_spec(conn, empty)
        assert ids(conn, "graph_admin", "shopgraph", "MATCH (n) RETURN n") == []


def test_public_grant_on_a_retired_label_is_revoked(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        conn.execute('GRANT SELECT ON shopgraph."Reviews" TO PUBLIC')
        v2 = Spec.from_dict(spec.to_dict())
        v2.version = 2
        del v2.labels["Reviews"]
        apply_spec(conn, v2)  # must not fail on the PUBLIC pseudo-role
        assert not conn.execute("SELECT has_table_privilege('public', 'shopgraph.\"Reviews\"', 'SELECT')").fetchone()[0]


def test_duplicate_vle_roles_apply(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        spec.vle_roles = ["graph_admin", "graph_admin"]
        apply_spec(conn, spec)
        assert can_run_vle(conn, "graph_admin")


def test_applying_one_graph_keeps_another_graphs_trusted_roles(database):
    """Upgrade path: the registry starts empty, other graphs' applied specs fill it."""
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        other, _ = drafted(conn)
        other.graph, other.vle_roles = "othergraph", ["support"]
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, other)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            governance.approve(conn, "othergraph", 1)
        apply_spec(conn, other)
        governance.record_apply(conn, other)
        conn.execute("DELETE FROM governed_ontology.vle_grant")  # as after an upgrade
        assert can_run_vle(conn, "support")

        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        assert can_run_vle(conn, "support")  # othergraph still trusts it

        # a graph that no longer exists stops vouching for its roles
        conn.execute("SELECT ag_catalog.drop_graph('othergraph', true)")
        apply_spec(conn, spec)
        assert not can_run_vle(conn, "support")


def test_retired_label_rows_end_at_the_next_load(database):
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        v2 = Spec.from_dict(spec.to_dict())
        v2.version = 2
        del v2.labels["Reviews"]
        stats = loader.load(conn, conn, v2, T2)
        assert stats.as_dict()["retired"] == {"Reviews": 4}
        open_rows = conn.execute(
            """SELECT count(*) FROM shopgraph."Reviews"
               WHERE ag_catalog.agtype_access_operator(properties, '"_valid_to"') IS NULL""").fetchone()[0]
        assert open_rows == 0


def test_stale_proposal_cannot_be_certified_after_a_newer_one(database):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            governance.approve(conn, "shopgraph", 1)
        v2, v3 = Spec.from_dict(spec.to_dict()), Spec.from_dict(spec.to_dict())
        v2.version, v3.version = 2, 3
        for v in (v2, v3):
            with conn.transaction(), db.as_role(conn, "editor"):
                governance.propose(conn, v)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            assert governance.approve(conn, "shopgraph", 3) == "certified"
        with pytest.raises(governance.GovernanceError, match="older than certified version 3"):
            with conn.transaction(), db.as_role(conn, "reviewer"):
                governance.approve(conn, "shopgraph", 2)


def test_votes_from_a_removed_approver_do_not_count(database):
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voter_b') THEN "
                     "CREATE ROLE voter_b NOLOGIN; END IF; "
                     "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'second_owner') THEN "
                     "CREATE ROLE second_owner NOLOGIN; END IF; END $$")
        conn.execute("GRANT second_owner TO voter_b")
        spec, _ = drafted(conn)
        spec.approvers, spec.min_approvals = ["ontology_owner", "second_owner"], 2
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)
        for r in ("reviewer", "voter_b"):
            with conn.transaction(), db.as_role(conn, r):
                governance.approve(conn, "shopgraph", 1)
        v2 = Spec.from_dict(spec.to_dict())
        v2.version = 2
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, v2)
        with conn.transaction(), db.as_role(conn, "voter_b"):
            assert governance.approve(conn, "shopgraph", 2) == "review"
        conn.execute("REVOKE second_owner FROM voter_b")  # voter_b leaves the approver role
        with conn.transaction(), db.as_role(conn, "reviewer"):
            assert governance.approve(conn, "shopgraph", 2) == "review"  # one valid vote of two


def test_audit_reports_rows_it_cannot_verify(database):
    from governed_ontology import audit
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        spec.labels["Customers"].properties = [p for p in spec.labels["Customers"].properties if p != "region"]
        apply_spec(conn, spec)
        loader.load(conn, conn, spec, T1)
        res = [r for r in audit.run(conn, spec, ["sales_north"]) if r.probe == "label:Customers"][0]
        assert res.ok and res.unverifiable == 2 and "unverifiable=2" in str(res)


def test_governance_tables_are_readable_only_by_proposer_and_approvers(database):
    """A stored spec can carry an LLM's reason that repeats a comment or a sample value (#9)."""
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        spec.labels["Orders"].inferred = {"method": "llm_judged", "reason": "secret sample 4111"}
        with conn.transaction(), db.as_role(conn, "editor"):
            governance.propose(conn, spec)

        def visible(role):
            with conn.transaction(), db.as_role(conn, role):
                return conn.execute(
                    "SELECT count(*) FROM governed_ontology.ontology_version WHERE spec::text LIKE '%%4111%%'"
                ).fetchone()[0]

        assert visible("editor") == 1    # its proposer
        assert visible("reviewer") == 1  # an approver
        assert visible("sales") == 0     # anyone else
        for fn in ("governing('shopgraph')", "valid_votes('shopgraph', 1, '{}')"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction(), db.as_role(conn, "sales"):
                    conn.execute(f"SELECT * FROM governed_ontology.{fn}")

        with conn.transaction(), db.as_role(conn, "reviewer"):
            assert governance.approve(conn, "shopgraph", 1) == "certified"
        with conn.transaction(), db.as_role(conn, "sales"):
            assert conn.execute("SELECT count(*) FROM governed_ontology.ontology_approval").fetchone()[0] == 0
        apply_spec(conn, spec)
        governance.record_apply(conn, spec)
        # applying must not hand the spec-returning functions back to PUBLIC
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction(), db.as_role(conn, "sales"):
                conn.execute("SELECT * FROM governed_ontology.governing('shopgraph')")

        # a reader still learns the shape of the labels it may read, and nothing else
        with conn.transaction(), db.as_role(conn, "sales"):
            shapes = governance.label_shapes(conn, "shopgraph")
        assert "Customers" in shapes and "Payments" not in shapes
        assert all("readers" not in d and "inferred" not in d for d in shapes.values())


def test_label_shapes_need_a_role_the_session_can_use(database):
    """Membership granted WITH INHERIT FALSE, SET FALSE gives no access, so it gives no shapes either."""
    with db.connect(database) as conn:
        roles(conn)
        governance.install(conn)
        spec, _ = drafted(conn)
        governance.propose(conn, spec)
        with conn.transaction(), db.as_role(conn, "reviewer"):
            governance.approve(conn, "shopgraph", 1)
        apply_spec(conn, spec)
        governance.record_apply(conn, spec)
        conn.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lena') THEN "
                     "CREATE ROLE lena LOGIN PASSWORD 'lena'; END IF; END $$")
        conn.execute("GRANT finance TO lena WITH INHERIT FALSE, SET FALSE")
    lena = "postgresql://lena:lena@" + database.split("@", 1)[1]
    with psycopg.connect(lena, autocommit=True) as c:
        with pytest.raises(psycopg.errors.RaiseException, match="cannot act as"):
            c.execute("SELECT governed_ontology.label_shapes_for('shopgraph', 'finance')")
        assert "Payments" not in (c.execute("SELECT governed_ontology.label_shapes('shopgraph')").fetchone()[0] or {})


def test_reader_joins_use_the_id_indexes_under_the_row_policy(database):
    """#34: the row check is written into the policy and graphid_eq is LEAKPROOF, so a reader's
    join can look up endpoints by index instead of scanning every row through a function."""
    with db.connect(database) as conn:
        roles(conn)
        spec, _ = drafted(conn)
        apply_spec(conn, spec, indexes=True)
        loader.load(conn, conn, spec, T1)
        assert conn.execute("SELECT proleakproof FROM pg_proc WHERE oid = "
                            "'ag_catalog.graphid_eq(ag_catalog.graphid, ag_catalog.graphid)'::regprocedure").fetchone()[0]
        quals = [q for (q,) in conn.execute("SELECT qual FROM pg_policies WHERE schemaname = 'shopgraph'")]
        assert quals and not any("row_ok" in q for q in quals)
        with conn.transaction(), db.as_role(conn, "sales_north"):
            conn.execute("SET LOCAL enable_seqscan = off")
            plan = "\n".join(r[0] for r in conn.execute(
                "EXPLAIN SELECT * FROM ag_catalog.cypher('shopgraph', $$ "
                "MATCH (o:Orders)-[e:ORDERS_CUSTOMER]->(c:Customers) RETURN e $$) AS (e ag_catalog.agtype)"))
        assert "Index Cond: (id = " in plan or "Index Cond: (end_id = " in plan or "Index Cond: (start_id = " in plan, plan
