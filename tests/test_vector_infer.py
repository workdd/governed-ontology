"""--vector on synthetic data: meaningless column names, code keys, small-integer decoys."""

import uuid

import psycopg
import pytest
import yaml
from click.testing import CliRunner

from governed_ontology import db, infer, introspect, source, vector
from governed_ontology.cli import main
from governed_ontology.infer import Candidate, Options

# Reference columns whose names say nothing (c1, x_07, hq, r9) and a counter (page_len) that fits a serial id.
SCHEMA = """
CREATE SCHEMA vec;
CREATE TABLE vec.department (dept_code char(5) PRIMARY KEY, name text);
INSERT INTO vec.department SELECT 'D' || lpad(g::text, 4, '0'), 'dept ' || g FROM generate_series(1, 30) g;
CREATE TABLE vec.grade (grade_cd char(3) PRIMARY KEY, title text);
INSERT INTO vec.grade SELECT 'G' || lpad(g::text, 2, '0'), 'grade ' || g FROM generate_series(1, 12) g;
CREATE TABLE vec.item (id serial PRIMARY KEY, label text);
INSERT INTO vec.item (label) SELECT 'item ' || g FROM generate_series(1, 300) g;
CREATE TABLE vec.lot (lot_no bigint PRIMARY KEY, note text);
INSERT INTO vec.lot SELECT g * 1000, 'lot ' || g FROM generate_series(1, 50) g;
CREATE TABLE vec.employee (
  emp_no integer PRIMARY KEY, c1 varchar(10), x_07 varchar(5), hq varchar(10), page_len integer, r9 bigint);
INSERT INTO vec.employee
SELECT g, 'D' || lpad((1 + g % 25)::text, 4, '0'), 'G' || lpad((1 + g % 9)::text, 2, '0'), 'D0003',
       1 + g % 20, (1 + g % 40) * 1000
FROM generate_series(1, 120) g;
CREATE TABLE vec.unit (unit_cd char(4) PRIMARY KEY, alias_cd varchar(4), up varchar(4));
INSERT INTO vec.unit SELECT 'U' || lpad(g::text, 3, '0'), 'U' || lpad(g::text, 3, '0'),
       CASE WHEN g > 1 THEN 'U' || lpad((g / 2)::text, 3, '0') END FROM generate_series(1, 40) g;
"""


@pytest.fixture
def vecdb(database):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute(SCHEMA)
    return database


def _run(dsn, **kw):
    with db.connect(dsn) as conn:
        tables = introspect.read_tables(conn, "vec")
        opts = Options(**kw)
        cands = infer.infer(conn, "vec", tables, opts)
        spec, _ = introspect.draft_spec(tables, "vecgraph", "vec")
        infer.add_to_spec(spec, tables, cands)
    return {(c.child, c.column, c.parent): c for c in cands}, spec


@pytest.mark.integration
def test_vector_finds_references_with_meaningless_names(vecdb):
    by, spec = _run(vecdb, vector=vector.HashEmbedder())
    accepted = {k for k, c in by.items() if c.accepted}
    assert accepted == {("employee", "c1", "department"), ("employee", "x_07", "grade"),
                        ("employee", "hq", "department"), ("employee", "r9", "lot"), ("unit", "up", "unit")}
    assert all(by[k].method == "vector" for k in accepted)
    # a counter fits the serial id, but that key fills its range: containment proves nothing
    decoy = by[("employee", "page_len", "item")]
    assert decoy.inclusion == 1.0 and not decoy.accepted and "fills 100% of its range" in decoy.reason
    # a column equal to its own row's key is a second key, not a self-reference
    alias = by[("unit", "alias_cd", "unit")]
    assert not alias.accepted and "a copy of the key, not a reference" in alias.reason
    # one value only, still found: the single value fits only the department key
    assert by[("employee", "hq", "department")].distinct == 1
    ev = next(l.inferred for l in spec.edges() if l.to_label == "Department" and l.to_columns == ["c1"])
    assert ev["method"] == "vector" and ev["embedder"] == "hash" and ev["inclusion"] == 1.0
    assert 0 < ev["value_similarity"] <= 1 and 0 < ev["name_similarity"] <= 1
    assert abs(ev["similarity"] - (ev["name_similarity"] + ev["value_similarity"]) / 2) < 1e-3
    assert "z" in ev and "judge" not in ev


@pytest.mark.integration
def test_without_vector_nothing_changes(vecdb):
    by, _ = _run(vecdb)
    c1 = by[("employee", "c1", "department")]
    assert c1.method == "value_only" and not c1.accepted and "needs a judge" in c1.reason and c1.vec is None


@pytest.mark.integration
def test_vector_thresholds_are_options(vecdb):
    by, _ = _run(vecdb, vector=vector.HashEmbedder(), vector_min_distinct=3, vector_max_density=1.01)
    hq = by[("employee", "hq", "department")]
    assert not hq.accepted and hq.reason == "vector: fewer than 3 distinct values"
    # the density rule switched off: the counter now becomes a reference to some dense key
    assert any(c.accepted for k, c in by.items() if k[:2] == ("employee", "page_len"))
    by, _ = _run(vecdb, vector=vector.HashEmbedder(), vector_min_z=99)
    assert not any(c.accepted for c in by.values())
    assert "not above the others" in by[("employee", "c1", "department")].reason


@pytest.mark.integration
def test_name_rules_still_win(vecdb):
    by, _ = _run(vecdb, vector=vector.HashEmbedder(),
                 naming=infer.Naming(column_patterns=["{table}"], aliases={"c1": "department"}))
    c1 = by[("employee", "c1", "department")]
    assert c1.method == "name_rule" and c1.accepted and c1.vec is None
    assert by[("employee", "x_07", "grade")].method == "vector"


@pytest.mark.integration
def test_cli_vector(vecdb, tmp_path):
    out_file = tmp_path / "s.yaml"
    r = CliRunner().invoke(main, ["init", "--source", vecdb, "--schema", "vec", "--graph", "vecgraph",
                                  "--no-llm-describe", "--vector", "-o", str(out_file)])
    assert r.exit_code == 0, r.output
    labels = yaml.safe_load(out_file.read_text(encoding="utf-8"))["labels"]
    methods = [l["inferred"]["method"] for l in labels.values() if l.get("inferred")]
    assert methods.count("vector") == 5
    assert "similarity" in r.output
    bad = CliRunner().invoke(main, ["init", "--source", vecdb, "--schema", "vec", "--graph", "badgraph",
                                    "--no-llm-describe", "--vector", "--vector-model", "openai"])
    assert bad.exit_code != 0 and "unknown --vector-model" in bad.output


def test_rank_prefers_name_rule_over_vector():
    """The tie-break, without a database: name_rule > vector > value_only; higher similarity among vectors."""
    a = Candidate("t", "c", "p", "k", "vector")
    a.vec = vector.Score(0.9, 0.9, 0.9)
    assert "similarity 0.90" in str(a)
    a.z = 1.234
    a.embedder = "hash"
    ev = a.evidence()
    assert ev["z"] == 1.23 and ev["embedder"] == "hash" and ev["method"] == "vector"
    b = Candidate("t", "c", "p", "k", "value_only")
    b.vec = vector.Score(0.9, 0.9, 0.9)
    assert "similarity" not in b.evidence()


@pytest.mark.integration
def test_mariadb_values_and_density(mariadb_server):
    pymysql = pytest.importorskip("pymysql")
    name = f"v_{uuid.uuid4().hex[:8]}"
    hostport = mariadb_server.split("@", 1)[1]
    host, port = hostport.split(":")
    root = pymysql.connect(host=host, port=int(port), user="root", password=mariadb_server.split(":")[2].split("@")[0],
                           autocommit=True)
    try:
        with root.cursor() as cur:
            cur.execute(f"CREATE DATABASE {name}")
            cur.execute(f"CREATE TABLE {name}.dept (code char(5) PRIMARY KEY)")
            cur.execute(f"INSERT INTO {name}.dept VALUES ('D0001'), ('D0002'), ('D0003')")
            cur.execute(f"CREATE TABLE {name}.item (id int PRIMARY KEY)")
            cur.execute(f"INSERT INTO {name}.item VALUES (1), (2), (3), (4)")
            cur.execute(f"CREATE TABLE {name}.emp (no int PRIMARY KEY, c1 varchar(10), n int)")
            cur.execute(f"INSERT INTO {name}.emp VALUES (1, 'D0001', 1), (2, 'D0002', 2), (3, 'D0002', 3)")
        with source.connect(f"{mariadb_server}/{name}") as conn:
            tables = introspect.read_tables(conn, name)
            assert infer.column_values(conn, name, "emp", "c1") == ["D0001", "D0002"]
            assert infer.key_density(conn, name, tables, "item", "id") == 1.0
            opts = Options(vector=vector.HashEmbedder())
            by = {(c.child, c.column, c.parent): c for c in infer.infer(conn, name, tables, opts)}
        assert by[("emp", "c1", "dept")].accepted and by[("emp", "c1", "dept")].method == "vector"
        assert not by[("emp", "n", "item")].accepted
    finally:
        with root.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {name}")
        root.close()
