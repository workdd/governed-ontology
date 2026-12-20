"""simulate: who gains or loses which rows if a proposed spec were applied, before anyone approves it."""

import json

import psycopg
import pytest
from click.testing import CliRunner
from test_mcp import served  # noqa: F401  (fixture)

from governed_ontology import db, governance
from governed_ontology.cli import apply_spec, main
from governed_ontology.simulate import simulate
from governed_ontology.spec import Spec

pytestmark = pytest.mark.integration


def proposed_from(conn) -> Spec:
    spec = Spec.from_dict(governance.applied_spec(conn, "shopgraph").to_dict())
    spec.version += 1
    spec.labels["Payments"].readers.append("support")  # a grant
    spec.labels["Reviews"].readers.remove("support")  # a revocation
    return spec


def live_state(conn):
    return (
        conn.execute("SELECT count(*) FROM ag_catalog.ag_graph").fetchone()[0],
        conn.execute("SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'gosim%'").fetchone()[0],
        conn.execute("""SELECT has_table_privilege('support', 'shopgraph."Payments"', 'SELECT'),
                               has_table_privilege('support', 'shopgraph."Reviews"', 'SELECT')""").fetchone(),
        governance.applied_spec(conn, "shopgraph").version,
    )


def visible(conn, role, label):
    with conn.transaction(), db.as_role(conn, role):
        if not conn.execute("SELECT has_table_privilege(current_user, %s, 'SELECT')",
                            (f'shopgraph."{label}"',)).fetchone()[0]:
            return 0
        return conn.execute(f'SELECT count(*) FROM shopgraph."{label}"').fetchone()[0]


def test_preview_matches_what_apply_then_shows(served):  # noqa: F811
    with db.connect(served["admin"]) as conn, db.connect(served["admin"]) as src:
        before = live_state(conn)
        approved = governance.applied_spec(conn, "shopgraph")
        proposed = proposed_from(conn)
        got = simulate(conn, src, approved, proposed, ["support", "sales_north", "finance"])
        assert live_state(conn) == before  # nothing applied, nothing left behind

        support = got["roles"]["support"]["labels"]
        assert support["Payments"]["approved"] == 0 and support["Payments"]["gained"] == 2
        assert support["Reviews"]["lost"] == support["Reviews"]["approved"] > 0
        assert support["Reviews"]["proposed"] == 0
        assert all(v["gained"] == v["lost"] == 0 for k, v in got["roles"]["finance"]["labels"].items())
        assert any(n.isupper() for n in support)  # edges are previewed too, and checked against apply below

        governance.propose(conn, proposed)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE reviewer")
            governance.approve(conn, proposed.graph, proposed.version)
        apply_spec(conn, proposed)
        governance.record_apply(conn, proposed)
        from governed_ontology import loader
        loader.load(conn, src, proposed)
        for role in ("support", "sales_north", "finance"):
            for label, row in got["roles"][role]["labels"].items():
                assert visible(conn, role, label) == row["proposed"], (role, label)


def test_no_change_and_unknown_role(served):  # noqa: F811
    with db.connect(served["admin"]) as conn, db.connect(served["admin"]) as src:
        approved = governance.applied_spec(conn, "shopgraph")
        same = Spec.from_dict(approved.to_dict())
        got = simulate(conn, src, approved, same, ["sales_north", "nobody_here"])
        assert all(v["gained"] == v["lost"] == 0 for v in got["roles"]["sales_north"]["labels"].values())
        assert got["roles"]["sales_north"]["labels"]["Customers"]["approved"] == 2  # north only
        assert got["roles"]["nobody_here"]["status"] == "unknown"
        assert "labels" not in got["roles"]["nobody_here"]


def test_cli_needs_an_approver_and_prints_changes(served, tmp_path):  # noqa: F811
    with db.connect(served["admin"]) as conn:
        f = tmp_path / "v2.yaml"
        f.write_text(proposed_from(conn).to_yaml(), encoding="utf-8")
    args = ["simulate", "--dsn", served["admin"], "--source", served["admin"], "--graph", "shopgraph",
            "--spec", str(f), "--role", "support"]
    out = CliRunner().invoke(main, args)
    assert out.exit_code == 0, out.output
    assert "Payments" in out.output and "+2" in out.output and "Reviews" in out.output
    j = json.loads(CliRunner().invoke(main, [*args, "--json"]).output)
    assert j["roles"]["support"]["labels"]["Payments"]["gained"] == 2
    denied = CliRunner().invoke(main, ["simulate", "--dsn", served["nina"], "--source", served["admin"],
                                       "--graph", "shopgraph", "--spec", str(f)])
    assert denied.exit_code != 0 and "approver" in denied.output
    with psycopg.connect(served["admin"]) as c:
        assert c.execute("SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'gosim%'").fetchone()[0] == 0


def test_inherited_chunk_access_on_the_notes_example(database):
    """Passages take their note's access: making a team-less note private hides its passages too."""
    from pathlib import Path

    from governed_ontology import loader
    root = Path(__file__).resolve().parents[1] / "examples/notes"
    with db.connect(database) as conn, db.connect(database) as src:
        conn.execute((root / "source.sql").read_text(encoding="utf-8"))
        conn.execute("""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN
              CREATE ROLE reviewer IN ROLE ontology_owner; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ana') THEN
              CREATE ROLE ana IN ROLE member, team_atlas; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cy') THEN
              CREATE ROLE cy IN ROLE member; END IF; END $$""")
        v1 = Spec.load(root / "ontology.yaml")
        governance.install(conn)
        for spec in (v1,):
            governance.propose(conn, spec)
            with conn.transaction():
                conn.execute("SET LOCAL ROLE reviewer")
                governance.approve(conn, spec.graph, spec.version)
            apply_spec(conn, spec)
            governance.record_apply(conn, spec)
            loader.load(conn, src, spec)
        v2 = Spec.from_dict(v1.to_dict())
        v2.version = 2
        v2.labels["Note"].row_acl.if_missing = "deny"
        got = simulate(conn, src, v1, v2, ["ana", "cy"])
        for who in ("ana", "cy"):
            labels = got["roles"][who]["labels"]
            assert labels["Note"]["lost"] == 1 and labels["Note"]["gained"] == 0
            assert labels["Passage"]["lost"] > 0, who  # inherited through PASSAGE_NOTE
        assert got["roles"]["ana"]["labels"]["Note"]["proposed"] == 2  # her team's two notes stay

        governance.propose(conn, v2)
        with conn.transaction():
            conn.execute("SET LOCAL ROLE reviewer")
            governance.approve(conn, v2.graph, v2.version)
        apply_spec(conn, v2)
        governance.record_apply(conn, v2)
        loader.load(conn, src, v2)
        for who in ("ana", "cy"):
            for label, row in got["roles"][who]["labels"].items():
                with conn.transaction(), db.as_role(conn, who):
                    n = conn.execute(f'SELECT count(*) FROM notegraph."{label}"').fetchone()[0]
                assert n == row["proposed"], (who, label)
