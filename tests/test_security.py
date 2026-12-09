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
