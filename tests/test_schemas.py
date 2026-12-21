"""One spec over several source schemas: `init --schema a --schema b` and `source.extra_schemas`."""

import json

import psycopg
import pytest
import yaml
from click.testing import CliRunner

from governed_ontology import db, impact, infer, introspect
from governed_ontology.infer import Naming, Options
from governed_ontology.introspect import ForeignKey, Table
from governed_ontology.spec import Label, Spec, SpecError, diff, identity_changes


def _spec(**kw):
    return Spec(graph="multi", version=1, schema="main", **kw)


def test_one_schema_specs_are_unchanged():
    s = _spec(labels={"A": Label("A", "vertex", "a", key=["id"])})
    assert s.to_dict()["source"] == {"schema": "main"}
    assert s.schemas == ["main"] and s.source_of("a") == ("main", "a")
    # a dot is part of the name unless what is before it is an extra schema
    assert s.source_of("odd.name") == ("main", "odd.name")


def test_extra_schemas_round_trip_and_resolve():
    s = _spec(extra_schemas=["hr", "ref"],
              labels={"A": Label("A", "vertex", "a", key=["id"]), "B": Label("B", "vertex", "hr.b", key=["id"])})
    d = s.to_dict()
    assert d["source"] == {"schema": "main", "extra_schemas": ["hr", "ref"]}
    back = Spec.from_dict(d)
    assert back.schemas == ["main", "hr", "ref"] and back.digest() == s.digest()
    assert back.source_of("hr.b") == ("hr", "b") and back.qualified("a") == "main.a"
    assert back.qualified("hr.b") == "hr.b"


@pytest.mark.parametrize("extra", [["main"], ["hr", "hr"], [""], "hr"])
def test_extra_schemas_are_checked(extra):
    with pytest.raises(SpecError, match="extra_schemas"):
        _spec(extra_schemas=extra).validate()


def test_diff_shows_the_schemas_and_a_moved_label():
    old = _spec(labels={"B": Label("B", "vertex", "b", key=["id"])})
    new = _spec(extra_schemas=["hr"], labels={"B": Label("B", "vertex", "hr.b", key=["id"])})
    assert any(c.label == "(source)" and "['main', 'hr']" in c.detail for c in diff(old, new))
    assert identity_changes(old, new) == {"B": ["source main.b -> hr.b"]}


def _tables():
    """main.dept, hr.dept (same name), hr.staff referencing both by code."""
    t = {
        "dept": Table("dept", ["code"], ["code"], column_types={"code": ("text", "S")}),
        "hr.dept": Table("hr.dept", ["id"], ["id"], column_types={"id": ("integer", "N")}, schema="hr"),
        "hr.tb_staff": Table("hr.tb_staff", ["id", "dept_code", "hr_dept"], ["id"], schema="hr",
                             column_types={"id": ("integer", "N"), "dept_code": ("text", "S"),
                                           "hr_dept": ("integer", "N")},
                             foreign_keys=[ForeignKey("fk", ["hr_dept"], "hr.dept", ["id"])]),
    }
    return t


def test_draft_names_labels_by_table_and_adds_the_schema_on_a_clash():
    spec, warnings = introspect.draft_spec(_tables(), "multi", "main", ["hr"])
    assert spec.extra_schemas == ["hr"]
    names = {l.name: l.table for l in spec.vertices()}
    assert names == {"Dept": "dept", "HrDept": "hr.dept", "TbStaff": "hr.tb_staff"}
    edge = spec.labels["TB_STAFF_HR_DEPT"]
    assert (edge.from_label, edge.to_label, edge.table) == ("TbStaff", "HrDept", "hr.tb_staff")
    assert not warnings


def test_naming_uses_the_table_name_without_its_schema():
    tables = _tables()
    n, dropped = Naming(table_prefixes=["tb_"], column_patterns=["{table}_{key}"],
                        aliases={"staff": "tb_staff", "d": "dept"}).cleaned(tables)
    # a bare name resolves to the one table with it; "dept" is the default schema's own table
    assert n.aliases == {"staff": "hr.tb_staff", "d": "dept"} and not dropped
    assert n.stems("hr.tb_staff", "tb_staff") == {"tb_staff", "staff"}
    cands = infer.find_candidates(tables, n, value_only=False)
    assert [(c.child, c.column, c.parent) for c in cands] == [("hr.tb_staff", "dept_code", "dept")]


def test_impact_takes_schema_table_column():
    spec, _ = introspect.draft_spec(_tables(), "multi", "main", ["hr"])
    rep = impact.impact(spec, "hr.tb_staff.hr_dept")
    assert rep["resolved"] == "hr.tb_staff.hr_dept" and rep["dependencies"]
    assert impact.impact(spec, "main.dept.code")["resolved"] == "main.dept.code"
    assert impact.impact(spec, "other.dept.code")["status"] == "unknown table"


SOURCE = """
CREATE SCHEMA org; CREATE SCHEMA ref; CREATE SCHEMA docs;
CREATE TABLE org.dept (oucode char(7) PRIMARY KEY, name text);
CREATE TABLE ref.dept (id int PRIMARY KEY, label text);  -- same table name, other schema
CREATE TABLE ref.position (positioncode char(3) PRIMARY KEY, title text);
CREATE TABLE org.users (id int PRIMARY KEY, oucode varchar(20), positioncode varchar(10),
                        ref_dept int REFERENCES ref.dept);
CREATE TABLE docs.doc (id int PRIMARY KEY, oucode varchar(20), author int);
INSERT INTO org.dept VALUES ('D1', 'one'), ('D22', 'two');
INSERT INTO ref.dept VALUES (1, 'x');
INSERT INTO ref.position VALUES ('P1', 'p');
INSERT INTO org.users VALUES (1, 'D1', 'P1', 1), (2, 'D22', 'P1', NULL);
INSERT INTO docs.doc VALUES (10, 'D22', 1), (11, 'D1', 2);
GRANT USAGE ON SCHEMA org, ref, docs TO support;
GRANT SELECT ON ALL TABLES IN SCHEMA org, ref, docs TO support;
"""


@pytest.mark.integration
def test_relations_across_schemas_are_inferred_and_load(database):
    from governed_ontology import loader
    from governed_ontology.cli import apply_spec
    with db.connect(database) as conn:
        conn.execute(SOURCE)
        tables = introspect.read_schemas(conn, ["org", "ref", "docs"])
        assert set(tables) == {"dept", "users", "ref.dept", "ref.position", "docs.doc"}
        # a declared foreign key into another schema points at that schema's table
        assert tables["users"].foreign_keys[0].ref_table == "ref.dept"
        spec, warnings = introspect.draft_spec(tables, "multigraph", "org", ["ref", "docs"])
        assert not warnings
        assert {l.name: l.table for l in spec.vertices()} == {
            "Dept": "dept", "Users": "users", "RefDept": "ref.dept", "Position": "ref.position", "Doc": "docs.doc"}
        cands = infer.infer(conn, "org", tables, Options(naming=Naming(column_patterns=["{key}"])))
        added = infer.add_to_spec(spec, tables, cands)
        assert sorted(added) == ["DOC_OUCODE", "USERS_OUCODE", "USERS_POSITIONCODE"]
        assert spec.labels["DOC_OUCODE"].table == "docs.doc"
        spec = Spec.from_dict(spec.to_dict())  # through YAML and back
        assert introspect.source_schema_changes(spec, introspect.spec_tables(conn, spec)) == ([], [])
        apply_spec(conn, spec)
        stats = loader.load(conn, conn, spec)
        assert not stats.dangling_edges
        rows = db.cypher(conn, "multigraph", "MATCH (d:Doc)-[:DOC_OUCODE]->(o:Dept) RETURN o.oucode", ["c"])
        assert sorted(json.loads(r[0]) for r in rows) == ["D1", "D22"]
        rows = db.cypher(conn, "multigraph", "MATCH (u:Users)-[:USERS_REF_DEPT]->(d:RefDept) RETURN d.label", ["c"])
        assert [json.loads(r[0]) for r in rows] == ["x"]


@pytest.mark.integration
def test_init_reads_several_schemas(database, tmp_path):
    from governed_ontology.cli import main
    with psycopg.connect(database, autocommit=True) as c:
        c.execute(SOURCE)
    naming = tmp_path / "naming.yaml"
    naming.write_text(yaml.safe_dump({"naming": {"column_patterns": ["{key}"]}}), encoding="utf-8")
    out = tmp_path / "spec.yaml"
    base = ["init", "--source", database, "--graph", "multigraph", "--no-llm-describe", "--naming", str(naming)]
    res = CliRunner().invoke(main, [*base, "--schema", "org", "--schema", "ref,docs", "-o", str(out)],
                             catch_exceptions=False)
    assert res.exit_code == 0, res.output
    d = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert d["source"] == {"schema": "org", "extra_schemas": ["ref", "docs"]}
    assert d["labels"]["DOC_OUCODE"]["source"]["table"] == "docs.doc"
    assert "3 relation(s) added" in res.output
    # one schema: as before, nothing from the others
    res = CliRunner().invoke(main, [*base, "--schema", "org", "-o", str(out)], catch_exceptions=False)
    d = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert d["source"] == {"schema": "org"} and set(d["labels"]) == {"Dept", "Users", "USERS_OUCODE"}
    assert "ref.dept is not a vertex" in res.output
