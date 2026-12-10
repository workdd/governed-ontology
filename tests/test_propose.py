"""--llm-propose on a schema that ignores naming conventions."""

import json
from types import SimpleNamespace

import pytest

from governed_ontology import db, governance, infer, introspect, loader
from governed_ontology.cli import apply_spec
from governed_ontology.infer import Naming, Options, Proposal, check_proposal
from governed_ontology.judge import ClaudeProposer, propose_prompt

LEGACY = """
CREATE SCHEMA legacy;
CREATE TABLE legacy.tb_cmp_project (project_id int PRIMARY KEY, project_nm text);
CREATE TABLE legacy.tb_user (user_seq int PRIMARY KEY, emp_no text NOT NULL UNIQUE, user_nm text);
CREATE TABLE legacy.tb_code (grp_cd text, cd text, cd_nm text, PRIMARY KEY (grp_cd, cd));
CREATE TABLE legacy.tb_cmp_vm (vm_id int PRIMARY KEY, prj_id int, owner_no text,
                               status_grp text, status_cd text, cpu_cnt int);
COMMENT ON COLUMN legacy.tb_cmp_vm.owner_no IS 'employee number of the owner';
INSERT INTO legacy.tb_cmp_project VALUES (1, 'alpha'), (2, 'beta'), (3, 'gamma');
INSERT INTO legacy.tb_user VALUES (1, 'E100', 'kim'), (2, 'E200', 'lee'), (3, 'E300', 'park');
INSERT INTO legacy.tb_code VALUES ('VM_ST', 'RUN', 'running'), ('VM_ST', 'STOP', 'stopped'),
                                  ('DISK_ST', 'RUN', 'attached');
INSERT INTO legacy.tb_cmp_vm VALUES
  (10, 1, 'E100', 'VM_ST', 'RUN', 2), (11, 2, 'E200', 'VM_ST', 'STOP', 1),
  (12, 3, 'E100', 'VM_ST', 'RUN', 3), (13, 1, 'E300', 'VM_ST', 'RUN', 2);
GRANT USAGE ON SCHEMA legacy TO sales;
GRANT SELECT ON ALL TABLES IN SCHEMA legacy TO sales;
"""

TRUTH = {
    ("tb_cmp_vm", ("prj_id",), "tb_cmp_project", ("project_id",)),
    ("tb_cmp_vm", ("owner_no",), "tb_user", ("emp_no",)),
    ("tb_cmp_vm", ("status_grp", "status_cd"), "tb_code", ("grp_cd", "cd")),
}


class FakeProposer:
    name = "fake"

    def __init__(self):
        self.calls, self.seen_samples = [], []

    def propose(self, child, tables, samples):
        self.calls.append(child.name)
        self.seen_samples.append(samples)
        if child.name != "tb_cmp_vm":
            return []
        return [
            Proposal(["prj_id"], "tb_cmp_project", ["project_id"], 0.9, "prj abbreviates project"),
            Proposal(["owner_no"], "tb_user", ["emp_no"], 0.8, "owner employee number"),
            # given in the other order than the key: must be reordered
            Proposal(["status_cd", "status_grp"], "tb_code", ["cd", "grp_cd"], 0.85, "code table"),
            Proposal(["cpu_cnt"], "tb_cmp_project", ["project_id"], 0.3, "guess"),  # values fit by coincidence
            Proposal(["vm_id"], "tb_user", ["user_seq"], 0.6, "wrong"),  # the data says no
            Proposal(["owner_no"], "tb_user", ["user_nm"], 0.5, "not a key"),
            Proposal(["prj_id"], "tb_nowhere", ["id"], 0.5, "hallucinated table"),
        ]


@pytest.fixture
def legacy(database):
    with db.connect(database) as conn:
        conn.execute(LEGACY)
    return database


def found(cands):
    return {c.pair for c in cands if c.accepted}


@pytest.mark.integration
def test_without_naming_nothing_is_found_by_name(legacy):
    with db.connect(legacy) as conn:
        tables = introspect.read_tables(conn, "legacy")
        cands = infer.infer(conn, "legacy", tables, Options())
    assert tables["tb_user"].unique_keys == [["emp_no"]]
    assert found(cands) & TRUTH == set()


@pytest.mark.integration
def test_naming_finds_unconventional_names(legacy):
    naming = Naming(table_prefixes=["tb_cmp_", "tb_"], column_patterns=["{table}_id", "{table}_no"],
                    aliases={"prj": "tb_cmp_project", "owner": "tb_user"})
    with db.connect(legacy) as conn:
        tables = introspect.read_tables(conn, "legacy")
        cands = infer.infer(conn, "legacy", tables, Options(naming=naming.cleaned(tables)[0]))
    # a composite code reference is not a naming pattern; --llm-propose finds that one
    assert found(cands) == TRUTH - {("tb_cmp_vm", ("status_grp", "status_cd"), "tb_code", ("grp_cd", "cd"))}


@pytest.mark.integration
def test_proposals_are_checked_against_keys_and_data(legacy):
    with db.connect(legacy) as conn:
        tables = introspect.read_tables(conn, "legacy")
        proposer = FakeProposer()
        cands = infer.infer(conn, "legacy", tables, Options(proposer=proposer))
    assert found(cands) == TRUTH
    by = {c.pair: c for c in cands}
    cpu = by[("tb_cmp_vm", ("cpu_cnt",), "tb_cmp_project", ("project_id",))]
    assert cpu.inclusion == 1.0 and not cpu.accepted and "confidence" in cpu.reason
    wrong = by[("tb_cmp_vm", ("vm_id",), "tb_user", ("user_seq",))]
    assert not wrong.accepted and "inclusion below" in wrong.reason
    reasons = sorted(c.reason for c in cands if c.reason.startswith("proposal rejected"))
    assert any("not a primary or unique key" in r for r in reasons)
    assert any("unknown table" in r for r in reasons)
    assert sorted(proposer.calls) == sorted(t for t, v in tables.items() if v.primary_key)
    assert all(s is None for s in proposer.seen_samples)  # no values unless --llm-samples
    # no value_only scan in propose mode
    assert not any(c.method == "value_only" for c in cands)


@pytest.mark.integration
def test_proposed_edges_load_through_unique_and_composite_keys(legacy):
    with db.connect(legacy) as conn:
        tables = introspect.read_tables(conn, "legacy")
        cands = infer.infer(conn, "legacy", tables, Options(proposer=FakeProposer()))
        spec, _ = introspect.draft_spec(tables, "legacygraph", "legacy")
        added = infer.add_to_spec(spec, tables, cands)
        owner = next(spec.labels[n] for n in added if spec.labels[n].to_label == "TbUser")
        status = next(spec.labels[n] for n in added if spec.labels[n].to_label == "TbCode")
        assert owner.to_key == ["emp_no"] and owner.to_columns == ["owner_no"]
        assert status.to_key == [] and status.to_columns == ["status_grp", "status_cd"]
        assert owner.inferred["method"] == "llm_proposed" and owner.inferred["judge"] == "fake"

        apply_spec(conn, spec)
        stats = loader.load(conn, conn, spec, None)
        assert not stats.as_dict().get("dangling_edges")
        rows = db.cypher(conn, "legacygraph",
                         f"MATCH (v:TbCmpVm)-[:{owner.name}]->(u:TbUser) RETURN v.vm_id, u.emp_no", ["v", "u"])
        assert sorted((int(str(a)), str(b).strip('"')) for a, b in rows) == [
            (10, "E100"), (11, "E200"), (12, "E100"), (13, "E300")]
        rows = db.cypher(conn, "legacygraph", f"MATCH (:TbCmpVm)-[:{status.name}]->(c:TbCode) RETURN c.cd", ["c"])
        assert sorted(str(r[0]).strip('"') for r in rows) == ["RUN", "RUN", "RUN", "STOP"]


@pytest.mark.integration
def test_duplicate_alternate_key_is_refused(legacy):
    with db.connect(legacy) as conn:
        tables = introspect.read_tables(conn, "legacy")
        cands = infer.infer(conn, "legacy", tables, Options(proposer=FakeProposer()))
        spec, _ = introspect.draft_spec(tables, "legacygraph", "legacy")
        infer.add_to_spec(spec, tables, cands)
        apply_spec(conn, spec)
        conn.execute("ALTER TABLE legacy.tb_user DROP CONSTRAINT tb_user_emp_no_key")
        conn.execute("INSERT INTO legacy.tb_user VALUES (4, 'E100', 'dup')")
        with pytest.raises(ValueError, match="not unique"):
            loader.load(conn, conn, spec, None)


def test_check_proposal_without_database():
    from governed_ontology.introspect import Table
    t = {"a": Table("a", ["id", "b_ref"], ["id"], column_types={"id": ("integer", "N"), "b_ref": ("text", "S")}),
         "b": Table("b", ["id", "code"], ["id"], column_types={"id": ("integer", "N"), "code": ("text", "S")},
                    unique_keys=[["code"]])}
    c, why = check_proposal(Proposal(["b_ref"], "b", ["id"], 1, ""), t["a"], t)
    assert c is None and "types" in why
    c, _ = check_proposal(Proposal(["b_ref"], "b", ["code"], 1, ""), t["a"], t)
    assert c.parent_columns == ["code"] and c.method == "llm_proposed"
    c, why = check_proposal(Proposal(["id"], "a", ["id"], 1, ""), t["a"], t)
    assert c is None and "itself" in why


class Client:
    def __init__(self, payload=None, error=None, stop="end_turn"):
        self.payload, self.error, self.stop, self.requests = payload, error, stop, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.requests.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop, model="claude-opus-5-5",
                               content=[SimpleNamespace(type="text", text=json.dumps(self.payload))])


def test_claude_proposer_request_and_failures():
    from governed_ontology.introspect import Table
    t = {"vm": Table("vm", ["id", "prj_id"], ["id"], column_types={"id": ("integer", "N"), "prj_id": ("integer", "N")},
                     comments={"prj_id": "project"}),
         "project": Table("project", ["project_id"], ["project_id"], column_types={"project_id": ("integer", "N")})}
    client = Client({"relations": [{"columns": ["prj_id"], "parent_table": "project",
                                    "parent_columns": ["project_id"], "confidence": 1.4, "reason": "abbrev"}]})
    got = ClaudeProposer(client=client).propose(t["vm"], t, None)
    assert got == [Proposal(["prj_id"], "project", ["project_id"], 1.0, "abbrev")]
    req = client.requests[0]
    assert req["output_config"]["format"]["type"] == "json_schema" and "prj_id integer" in req["messages"][0]["content"]
    assert "Example values" not in propose_prompt(t["vm"], t, None)
    assert "Example values" in propose_prompt(t["vm"], t, {"prj_id": ["1", "2"]})
    with pytest.raises(RuntimeError, match="no usable answer"):
        ClaudeProposer(client=Client({}, stop="refusal")).propose(t["vm"], t, None)
    with pytest.raises(RuntimeError, match="unreadable"):
        ClaudeProposer(client=Client({"nope": 1})).propose(t["vm"], t, None)
    with pytest.raises(RuntimeError, match="credentials"):
        ClaudeProposer(client=Client(error=TypeError("Could not resolve authentication method"))).propose(
            t["vm"], t, None)
