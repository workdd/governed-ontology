"""The README walkthrough, run through the CLI."""

from urllib.parse import quote

import psycopg
import pytest
import yaml
from click.testing import CliRunner
from psycopg.conninfo import make_conninfo

from governed_ontology import launch
from governed_ontology.cli import main

pytestmark = pytest.mark.integration


def as_role(dsn: str, role: str) -> str:
    return f"{dsn}?options={quote(f'-c role={role}')}"


def run(*args, ok=True):
    result = CliRunner().invoke(main, list(args), catch_exceptions=False)
    if ok:
        assert result.exit_code == 0, result.output
    return result


def test_walkthrough(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN "
                  "CREATE ROLE reviewer NOLOGIN IN ROLE ontology_owner; END IF; "
                  "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_north') THEN "
                  "CREATE ROLE sales_north NOLOGIN IN ROLE sales, region_north; END IF; END $$")
    spec_file = tmp_path / "ontology.yaml"
    out = run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(spec_file))
    assert "support can read only columns" in out.output

    d = yaml.safe_load(spec_file.read_text(encoding="utf-8"))
    d["labels"]["Customers"]["row_acl"] = {"column": "region", "role": "region_{value}"}
    d["governance"]["approvers"] = ["ontology_owner"]
    spec_file.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")

    assert "readers match" in run("grants", "--source", database, str(spec_file)).output
    assert "SELECT has_table_privilege" not in run("policy", "render", str(spec_file)).output
    assert "CREATE POLICY" in run("policy", "render", str(spec_file)).output

    run("ontology", "install", "--dsn", database)
    first = run("ontology", "propose", "--dsn", database, str(spec_file)).output
    assert "added" in first  # the first proposal is compared with an empty spec
    denied = run("ontology", "approve", "--dsn", database, "--graph", "shopgraph", "--version", "1", ok=False)
    assert "proposer cannot approve" in denied.output
    approved = run("ontology", "approve", "--dsn", as_role(database, "reviewer"),
                   "--graph", "shopgraph", "--version", "1").output
    assert "certified" in approved and "then `governed-ontology load --graph shopgraph --source SOURCE_DSN`" in approved
    first_apply = run("apply", "--dsn", database, "--graph", "shopgraph").output
    assert "indexes created" in first_apply and ", 0 indexes" not in first_apply  # indexes by default
    # --indexes on a version that is already applied adds any missing, without applying it again
    applied = run("apply", "--dsn", database, "--graph", "shopgraph", "--indexes").output
    assert "already applied; 0 indexes created" in applied
    with psycopg.connect(database, autocommit=True) as c:
        cols = {r[0] for r in c.execute(
            "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
            "WHERE i.indrelid = 'shopgraph.\"ORDERS_CUSTOMER\"'::regclass")}
        assert {"id", "start_id", "end_id"} <= cols
        from governed_ontology import db as gdb
        assert gdb.ensure_indexes(c, "shopgraph", "ORDERS_CUSTOMER", True) == []  # nothing twice
    assert "already applied" in run("apply", "--dsn", database, "--graph", "shopgraph", ok=False).output
    # --reapply rewrites the applied version's policy, e.g. after an upgrade or a change by hand
    with psycopg.connect(database, autocommit=True) as c:
        c.execute('DROP POLICY governed_ontology_read ON shopgraph."Customers"')
        c.execute('CREATE POLICY governed_ontology_read ON shopgraph."Customers" FOR SELECT USING (true)')
        logged = c.execute("SELECT count(*) FROM governed_ontology.apply_log").fetchone()[0]
    assert "applied again" in run("apply", "--dsn", database, "--graph", "shopgraph", "--reapply").output
    with psycopg.connect(database, autocommit=True) as c:
        qual = c.execute("SELECT qual FROM pg_policies WHERE schemaname = 'shopgraph' AND tablename = 'Customers'").fetchone()[0]
        assert "member_of" in qual
        assert c.execute("SELECT count(*) FROM governed_ontology.apply_log").fetchone()[0] == logged

    loaded = run("load", "--dsn", database, "--source", database, "--graph", "shopgraph", "--as-of", "2026-01-01")
    assert "created" in loaded.output and "Customers=3" in loaded.output
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")
    run("load", "--dsn", database, "--source", database, "--graph", "shopgraph", "--as-of", "2026-02-01")

    report = run("audit", "--dsn", database, "--graph", "shopgraph", "--role", "sales_north", "--role", "support")
    assert "0 leaking probe(s)" in report.output
    assert "denied" in report.output  # variable-length paths

    status = run("ontology", "status", "--dsn", database, "--graph", "shopgraph").output
    assert "v1" in status and "certified" in status and "reviewer" in status

    run("snapshot", "--dsn", database, "--graph", "shopgraph", "--as-of", "2026-01-15", "--target", "shop_jan")

    v2 = tmp_path / "v2.yaml"
    d["version"] = 2
    d["labels"]["Payments"]["readers"].append("sales")
    v2.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    assert "[ACCESS WIDENED]" in run("diff", str(spec_file), str(v2)).output
    drift = run("grants", "--source", database, str(v2), ok=False)
    assert drift.exit_code == 1 and "cannot read source table payments" in drift.output


def test_apply_refuses_a_kept_label_name_for_a_different_relationship(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN "
                  "CREATE ROLE reviewer NOLOGIN IN ROLE ontology_owner; END IF; END $$")
    v1 = tmp_path / "v1.yaml"
    run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(v1))
    d = yaml.safe_load(v1.read_text(encoding="utf-8"))
    d["governance"]["approvers"] = ["ontology_owner"]
    v1.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    run("ontology", "install", "--dsn", database)
    run("ontology", "propose", "--dsn", database, str(v1))
    run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph", "--version", "1")
    run("apply", "--dsn", database, "--graph", "shopgraph")
    run("load", "--dsn", database, "--source", database, "--graph", "shopgraph", "--as-of", "2026-01-01")

    v2 = tmp_path / "v2.yaml"
    d["version"] = 2
    original = d["labels"]["ORDERS_CUSTOMER"]
    d["labels"]["ORDERS_CUSTOMER"] = d["labels"]["ORDERS_PRODUCT"]  # same name, now orders -> products
    v2.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    proposed = run("ontology", "propose", "--dsn", database, str(v2))
    assert "apply will refuse" in proposed.output and "ORDERS_CUSTOMER" in proposed.output
    run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph", "--version", "2")
    refused = run("apply", "--dsn", database, "--graph", "shopgraph", ok=False)
    assert refused.exit_code != 0 and "ORDERS_CUSTOMER: endpoints" in refused.output
    assert "new label name" in refused.output
    with psycopg.connect(database, autocommit=True) as c:
        assert c.execute("SELECT max(version) FROM governed_ontology.apply_log").fetchone()[0] == 1
        c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'editor') THEN "
                  "CREATE ROLE editor NOLOGIN; END IF; END $$")

    # retire the label, then bring the name back with the new meaning: still refused
    d["labels"].pop("ORDERS_CUSTOMER")
    d["version"] = 3
    v3 = tmp_path / "v3.yaml"
    v3.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    run("ontology", "propose", "--dsn", database, str(v3))
    run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph", "--version", "3")
    run("apply", "--dsn", database, "--graph", "shopgraph")
    d["version"] = 4
    d["labels"]["ORDERS_CUSTOMER"] = d["labels"]["ORDERS_PRODUCT"]
    v4 = tmp_path / "v4.yaml"
    v4.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    # a proposer who cannot read the applied versions or the labels still gets the proposal in
    proposed = run("ontology", "propose", "--dsn", as_role(database, "editor"), str(v4))
    assert "proposed shopgraph v4" in proposed.output and "could not check" in proposed.output
    run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph", "--version", "4")
    refused = run("apply", "--dsn", database, "--graph", "shopgraph", ok=False)
    assert refused.exit_code != 0 and "ORDERS_CUSTOMER: endpoints" in refused.output
    # the same name with its original meaning comes back fine
    d["version"] = 5
    d["labels"]["ORDERS_CUSTOMER"] = original
    v5 = tmp_path / "v5.yaml"
    v5.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
    run("ontology", "propose", "--dsn", database, str(v5))
    run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph", "--version", "5")
    run("apply", "--dsn", database, "--graph", "shopgraph")


def test_init_naming_from_a_file(database, tmp_path):
    out_file = tmp_path / "ontology.yaml"
    args = ["init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(out_file)]
    out = run(*args, "--infer")
    assert "no naming conventions" in out.output and "0 relation(s) added" in out.output
    assert "naming" not in yaml.safe_load(out_file.read_text(encoding="utf-8"))

    naming_file = tmp_path / "naming.yaml"
    naming_file.write_text(yaml.safe_dump({"naming": {
        "column_patterns": ["{table}_{key}", "{tbl}_x"], "aliases": {"product": "products"}}}), encoding="utf-8")
    out = run(*args, "--naming", str(naming_file))
    assert "dropped pattern '{tbl}_x'" in out.output
    assert "REVIEWS_PRODUCT" in out.output
    d = yaml.safe_load(out_file.read_text(encoding="utf-8"))
    assert d["naming"] == {"table_prefixes": [], "column_patterns": ["{table}_{key}"],
                           "aliases": {"product": "products"}, "by": "file"}
    assert d["labels"]["REVIEWS_PRODUCT"]["inferred"]["pattern"] == "{table}_{key}"

    # the spec just written works as the naming file of the next run
    out = run(*args, "--naming", str(out_file))
    assert "REVIEWS_PRODUCT" in out.output
    naming_file.write_text(yaml.safe_dump({"naming": {"aliases": ["product"]}}), encoding="utf-8")
    bad = run(*args, "--naming", str(naming_file), ok=False)
    assert bad.exit_code != 0 and "must be lists" in bad.output
    bad = run(*args, "--naming", str(naming_file), "--llm-naming", ok=False)
    assert bad.exit_code != 0 and "not both" in bad.output


def test_init_from_spec_keeps_reviewed_decisions(database, tmp_path):
    first = tmp_path / "v1.yaml"
    args = ["init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe"]
    run(*args, "-o", str(first))
    d = yaml.safe_load(first.read_text(encoding="utf-8"))
    labels = d["labels"]
    # review: rename, flip one edge, narrow readers and properties, add a row ACL, leave a table out
    labels["Customer"] = labels.pop("Customers")
    labels["Customer"]["properties"].remove("email")
    labels["Customer"]["readers"].remove("support")
    labels["Customer"]["row_acl"] = {"column": "region", "role": "region_{value}"}
    placed = labels.pop("ORDERS_CUSTOMER")
    s = placed["source"]
    s["from"], s["to"], s["from_columns"], s["to_columns"] = "Customer", "Orders", s["to_columns"], s["from_columns"]
    labels["PLACED"] = placed
    del labels["Payments"], labels["PAYMENTS_ORDER"]
    d["exclude"] = ["payments"]
    d["governance"]["approvers"] = ["ontology_owner"]
    first.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")

    with psycopg.connect(database, autocommit=True) as c:
        c.execute("ALTER TABLE shop.customers ADD COLUMN tier text")
        c.execute("CREATE TABLE shop.stores (id int PRIMARY KEY, name text)")
        c.execute("GRANT SELECT ON shop.stores TO sales")
    try:
        second = tmp_path / "v2.yaml"
        out = run(*args, "-o", str(second), "--from-spec", str(first)).output
        assert "1 new" in out and "new, review: Stores" in out and "excluded: Payments (payments)" in out
        assert "source columns ['email', 'tier'] are not properties" in out
        assert "source readers ['support'] of customers are not readers" in out
        v2 = yaml.safe_load(second.read_text(encoding="utf-8"))
        assert v2["version"] == 2 and v2["exclude"] == ["payments"]
        assert v2["governance"]["approvers"] == ["ontology_owner"]
        c2 = v2["labels"]["Customer"]
        assert "email" not in c2["properties"] and "tier" not in c2["properties"]
        assert "support" not in c2["readers"] and c2["row_acl"]["column"] == "region"
        assert v2["labels"]["PLACED"]["source"]["from"] == "Customer"
        assert {"Customers", "ORDERS_CUSTOMER", "Payments", "PAYMENTS_ORDER"}.isdisjoint(v2["labels"])

        strict = run(*args, "-o", str(tmp_path / "v3.yaml"), "--from-spec", str(first), "--strict", ok=False)
        assert strict.exit_code != 0 and "not in" in strict.output and "Stores" in strict.output
        assert not (tmp_path / "v3.yaml").exists()
        d["exclude"].append("stores")
        first.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
        run(*args, "-o", str(tmp_path / "v3.yaml"), "--from-spec", str(first), "--strict")
    finally:
        with psycopg.connect(database, autocommit=True) as c:
            c.execute("DROP TABLE shop.stores")
            c.execute("ALTER TABLE shop.customers DROP COLUMN tier")


def test_a_rename_goes_through_governance_and_keeps_its_meaning(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN "
                  "CREATE ROLE reviewer NOLOGIN IN ROLE ontology_owner; END IF; END $$")
    f = tmp_path / "spec.yaml"
    run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(f))
    d = yaml.safe_load(f.read_text(encoding="utf-8"))
    d["governance"]["approvers"] = ["ontology_owner"]

    def ship(version, ok=True):
        d["version"] = version
        f.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
        proposed = run("ontology", "propose", "--dsn", database, str(f)).output
        run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph",
            "--version", str(version))
        return proposed, run("apply", "--dsn", database, "--graph", "shopgraph", ok=ok)

    run("ontology", "install", "--dsn", database)
    ship(1)
    run("load", "--dsn", database, "--source", database, "--graph", "shopgraph", "--as-of", "2026-01-01")

    labels = d["labels"]
    labels["Customer"] = {**labels.pop("Customers"), "renamed_from": "Customers"}
    labels["PLACED_BY"] = {**labels.pop("ORDERS_CUSTOMER"), "renamed_from": "ORDERS_CUSTOMER"}
    labels["PLACED_BY"]["source"]["to"] = "Customer"
    proposed, _ = ship(2)
    assert "renamed  Customer: from Customers" in proposed and "apply will refuse" not in proposed
    loaded = run("load", "--dsn", database, "--source", database, "--graph", "shopgraph", "--as-of", "2026-02-01")
    assert "retired" not in loaded.output

    # a rename may not change what the label reads
    labels["Item"] = {**labels.pop("Products"), "renamed_from": "Products"}
    labels["Item"]["source"]["table"] = "customers"
    labels["ORDERS_PRODUCT"]["source"]["to"] = "Item"
    proposed, refused = ship(3, ok=False)
    assert "apply will refuse" in proposed
    assert refused.exit_code != 0 and "Item: source shop.products -> shop.customers" in refused.output


def test_init_valid_from_column(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("ALTER TABLE shop.orders ADD COLUMN updated_at timestamp")
        c.execute("ALTER TABLE shop.products ADD COLUMN updated_at text")  # not a time: left alone
    f = tmp_path / "spec.yaml"
    out = run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(f),
              "--valid-from-column", "updated_at").output
    assert "valid_from updated_at: 3 label(s): Orders, ORDERS_CUSTOMER, ORDERS_PRODUCT" in out
    d = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert d["labels"]["Orders"]["source"]["valid_from"] == "updated_at"
    assert "valid_from" not in d["labels"]["Products"]["source"]
def test_status_reports_a_stale_graph(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN "
                  "CREATE ROLE reviewer NOLOGIN IN ROLE ontology_owner; END IF; END $$")
    never = run("status", "--dsn", database, "--graph", "shopgraph", ok=False)
    assert never.exit_code == 1 and "never loaded" in never.output
    f = tmp_path / "spec.yaml"
    run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "--no-llm-describe", "-o", str(f))
    d = yaml.safe_load(f.read_text(encoding="utf-8"))
    d["governance"]["approvers"] = ["ontology_owner"]

    def certify(version):
        d["version"] = version
        f.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
        run("ontology", "propose", "--dsn", database, str(f))
        run("ontology", "approve", "--dsn", as_role(database, "reviewer"), "--graph", "shopgraph",
            "--version", str(version))

    run("ontology", "install", "--dsn", database)
    certify(1)
    run("apply", "--dsn", database, "--graph", "shopgraph")
    run("load", "--dsn", database, "--source", database, "--graph", "shopgraph", "--as-of", "2026-01-01")
    fresh = run("status", "--dsn", database, "--graph", "shopgraph", "--max-age", "1h")
    assert fresh.output.strip().endswith("ok") and "applied v1" in fresh.output

    with psycopg.connect(database, autocommit=True) as c:
        c.execute("UPDATE governed_ontology.load_log SET loaded_at = now() - interval '2 days'")
    old = run("status", "--dsn", database, "--graph", "shopgraph", "--max-age", "1d", ok=False)
    assert old.exit_code == 1 and "ran 2d ago, more than 1d" in old.output
    assert run("status", "--dsn", database, "--graph", "shopgraph").exit_code == 0  # no --max-age: age is not checked

    d["labels"]["Customers"]["readers"].remove("support")
    certify(2)
    waiting = run("status", "--dsn", database, "--graph", "shopgraph", "--json")
    import json
    assert json.loads(waiting.output)["certified_waiting"] == 2
    run("apply", "--dsn", database, "--graph", "shopgraph")
    stale = run("status", "--dsn", database, "--graph", "shopgraph", ok=False)
    assert "v2 was applied after the last load (v1)" in stale.output
    bad = run("status", "--dsn", database, "--graph", "shopgraph", "--max-age", "soon", ok=False)
    assert bad.exit_code == 2 and "30m, 6h, 1d or 2w" in bad.output


def test_prune_counts_unless_told_yes(database):
    dry = run("prune", "--dsn", database, "--graph", "shopgraph", "--before", "2026-01-01").output
    assert "would prune 0 versions" in dry and "--yes" in dry
    done = run("prune", "--dsn", database, "--graph", "shopgraph", "--before", "2026-01-01", "--yes").output
    assert done.startswith("pruned 0 versions")
    with psycopg.connect(database, autocommit=True) as c:
        assert c.execute("SELECT count(*) FROM governed_ontology.prune_log").fetchone()[0] == 1


def test_init_llm_describe(database, tmp_path, monkeypatch):
    from test_describe import Scripted

    import governed_ontology.judge as judge
    client = Scripted(
        {"labels": [{"label": "Customers", "description": "people who buy", "synonyms": ["clients"],
                     "properties": [{"property": "name", "description": "full name"}]}]},
        {"terms": [{"key": "order_count", "name": "Order count", "definition": "number of Orders",
                    "expr": "count(*)", "labels": ["Orders"], "synonyms": []}]},
        {"rules": [], "derived": [], "metrics": [
            {"key": "orders_total", "label": "Orders", "aggregate": "count", "field": "", "filter_rules": [],
             "via": [], "group_by": [], "time_field": "", "time_grain": "", "unit_field": "", "description": ""}]})
    monkeypatch.setattr(judge, "claude_client", lambda: client)
    out_file = tmp_path / "o.yaml"
    out = run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "-o", str(out_file))
    d = yaml.safe_load(out_file.read_text(encoding="utf-8"))
    assert d["labels"]["Customers"]["meaning"]["description"] == "people who buy"
    assert d["terms"]["order_count"]["labels"] == ["Orders"]
    assert d["metrics"]["orders_total"] == {"label": "Orders", "aggregate": "count", "by": "llm:claude-x"}
    assert "label(s) described, 1 term(s) added" in out.output
    assert "Example values" not in client.calls[0]["messages"][0]["content"]


def test_init_llm_describe_reports_a_spec_error_without_a_traceback(database, tmp_path, monkeypatch):
    import governed_ontology.describe as describe
    import governed_ontology.judge as judge
    from governed_ontology.spec import SpecError

    def boom(*a, **k):
        raise SpecError("term x: mentions ['Y'] outside its labels")
    monkeypatch.setattr(judge, "claude_client", lambda: object())
    monkeypatch.setattr(describe, "fill_meaning", boom)
    out_file = tmp_path / "o.yaml"
    out = run("init", "--source", database, "--schema", "shop", "--graph", "shopgraph", "-o", str(out_file), ok=False)
    assert out.exit_code == 1
    assert "describe: term x: mentions ['Y'] outside its labels; nothing written" in out.output
    assert not out_file.exists()


@pytest.mark.parametrize("command", ["init", "quickstart", "start"])
def test_the_removed_llm_backend_is_refused_with_what_to_use_instead(command, monkeypatch):
    given = {"init": ["--source", "postgresql://nobody@127.0.0.1:1/none", "--graph", "ggg"], "start": [],
             "quickstart": ["--dsn", "postgresql://nobody@127.0.0.1:1/none", "--graph", "ggg"]}[command]
    out = run(command, *given, "--llm-backend", "claude-code", ok=False)
    assert out.exit_code == 2 and "removed in 0.19.0" in out.output
    assert "ONTOLOGY_LLM_ENDPOINT" in out.output and "--allow-propose" in out.output
    monkeypatch.setenv("GOVERNED_ONTOLOGY_LLM_BACKEND", "claude-code")
    assert run(command, *given, ok=False).output == out.output
    assert "--llm-backend" not in run(command, "--help").output


def test_quickstart_goes_from_a_schema_to_an_mcp_command(database, tmp_path):
    spec_file = tmp_path / "quick.yaml"
    out = run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "quickgraph",
              "--no-llm-describe", "-o", str(spec_file)).output
    assert spec_file.exists()
    assert "proposed quickgraph v1" in out
    assert "approved quickgraph v1 as quickgraph_approver" in out
    assert "applied quickgraph v1" in out
    assert "claude mcp add quickgraph" in out and "role%3Dfinance" in out  # served as a reader, never as owner
    reader_dsn = out.split("ONTOLOGY_DSN='")[1].split("'")[0]
    with psycopg.connect(reader_dsn) as c:
        assert c.execute("SELECT current_user").fetchone()[0] == "finance"
    d = yaml.safe_load(spec_file.read_text(encoding="utf-8"))
    assert d["governance"]["approvers"] == ["quickgraph_approver"]
    with psycopg.connect(database, autocommit=True) as c:
        status, proposer, approver = c.execute(
            "SELECT v.status, v.proposed_by, a.approver FROM governed_ontology.ontology_version v "
            "JOIN governed_ontology.ontology_approval a USING (graph, version) WHERE v.graph = 'quickgraph'").fetchone()
        assert status == "certified" and proposer != approver == "quickgraph_approver"
        c.execute("SET ROLE finance")
        assert c.execute('SELECT count(*) FROM quickgraph."Orders"').fetchone()[0] > 0
    again = run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "quickgraph",
                "--no-llm-describe", "-o", str(tmp_path / "again.yaml"), ok=False)
    assert again.exit_code == 1 and "quickgraph already has versions" in again.output


@pytest.mark.parametrize("graph, prefix, start", [
    ("installedgraph", "/usr/local", ""), ("uvxgraph", "/home/ada/.cache/uv/archive-v0/9TBsPhgHBIkY3lfi", "uvx ")])
def test_quickstart_prints_commands_that_work_as_pasted(database, tmp_path, monkeypatch, graph, prefix, start):
    monkeypatch.setattr("sys.prefix", prefix)
    monkeypatch.setattr(launch, "find_spec", lambda module: None)
    out = run("quickstart", "--dsn", database, "--schema", "shop", "--graph", graph, "--no-llm-describe",
              "-o", str(tmp_path / "g.yaml")).output
    assert f"\n{start}governed-ontology start --dsn" in out and f"\n{start}governed-ontology load --dsn" in out
    assert f"' -- {start}governed-ontology mcp --graph {graph}" in out


def test_quickstart_stops_before_writing_when_the_schema_has_nothing_to_read(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("CREATE SCHEMA empty_one")
        c.execute("CREATE SCHEMA keyless CREATE TABLE notes (body text)")
        c.execute("INSERT INTO keyless.notes VALUES ('a'), ('a')")
    spec = tmp_path / "s.yaml"
    for schemas, wrong in (("shpo", "shpo"), ("empty_one", "empty_one"), ("shop,shpo", "shpo")):
        out = run("quickstart", "--dsn", database, "--schema", schemas, "--graph", "typograph", "--no-llm-describe",
                  "-o", str(spec), ok=False)
        assert out.exit_code == 1 and f"no schema {wrong} with tables" in out.output
        assert "Schemas it can read: " in out.output and "shop" in out.output.split("can read: ")[1]
        assert "grant SELECT" not in out.output and not spec.exists()
        with psycopg.connect(database) as c:
            assert c.execute("SELECT to_regnamespace('governed_ontology')").fetchone()[0] is None
    assert "no schema shpo" in run("init", "--source", database, "--schema", "shpo", "--graph", "typograph", ok=False).output
    out = run("quickstart", "--dsn", database, "--schema", "keyless", "--graph", "typograph", "--no-llm-describe",
              "-o", str(spec), ok=False)
    assert out.exit_code == 1 and "primary key" in out.output and "Nothing was proposed" in out.output
    with psycopg.connect(database) as c:
        assert c.execute("SELECT count(*) FROM governed_ontology.ontology_version").fetchone()[0] == 0
        c.execute("INSERT INTO governed_ontology.apply_log (graph, version) VALUES ('shop', 1)")  # as a graph in Neo4j leaves
        c.execute("CREATE TABLE shop.logs (id int PRIMARY KEY) PARTITION BY RANGE (id)")
        c.execute("CREATE SCHEMA parts CREATE TABLE logs_1 (id int PRIMARY KEY)")
        c.execute("ALTER TABLE shop.logs ATTACH PARTITION parts.logs_1 FOR VALUES FROM (0) TO (9)")
    for schema in ("shop", "parts"):  # parts holds only a partition of a table elsewhere
        run("init", "--source", database, "--schema", schema, "--graph", "shop", "--no-llm-describe", "-o", str(spec))


def refused(dsn, *args, graph="ggg"):
    """The one line quickstart prints for what stops it."""
    out = CliRunner().invoke(main, ["quickstart", "--dsn", dsn, "--schema", "shop", "--graph", graph, "--no-llm-describe",
                                    *args], catch_exceptions=False)
    assert out.exit_code == 1 and out.output.startswith("Error: ") and out.output.count("\n") == 1, out.output
    return out.output


def test_quickstart_says_in_one_line_what_stopped_it(database, plain_database):
    bad = make_conninfo(plain_database, password="wr0ng-one")
    said = refused(bad)
    assert "did not accept the password for user postgres" in said and "wr0ng-one" not in said
    with pytest.raises(psycopg.OperationalError):  # the traceback, for whoever asks
        run("--debug", "quickstart", "--dsn", bad, "--schema", "shop", "--graph", "ggg")
    assert "host name in the address does not resolve" in refused("postgresql://u:s3cret@no-such-host.invalid/db")
    assert "3 or more characters" in refused(database, graph="ab") and "letters, digits" in refused(database, graph="a-graph")


def test_quickstart_names_the_right_a_login_lacks(database, plain_database, tmp_path):
    spec = str(tmp_path / "r.yaml")
    for dsn in (database, plain_database):
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("DROP ROLE IF EXISTS cli_plain")
            c.execute("CREATE ROLE cli_plain LOGIN PASSWORD 'p' CREATEROLE")
            c.execute("GRANT USAGE ON SCHEMA shop TO cli_plain")
            c.execute("GRANT SELECT ON ALL TABLES IN SCHEMA shop TO cli_plain")
    try:
        said = refused(make_conninfo(database, user="cli_plain", password="p"), "-o", spec)
        assert "takes a superuser" in said and "without the AGE extension" in said
        with psycopg.connect(database) as c:  # before: version 1 was approved, and only then apply failed
            assert c.execute("SELECT to_regnamespace('governed_ontology')").fetchone()[0] is None
        login = make_conninfo(plain_database, user="cli_plain", password="p")
        assert "GRANT CREATE ON DATABASE" in refused(login, "-o", spec)
        run("ontology", "install", "--dsn", plain_database)
        assert "belongs to postgres: connect as postgres" in refused(login, "-o", spec)
    finally:
        for dsn in (database, plain_database):
            with psycopg.connect(dsn, autocommit=True) as c:
                c.execute("DROP OWNED BY cli_plain")
                c.execute("DROP ROLE cli_plain")


def test_quickstart_offers_the_reader_of_the_most_labels_and_a_load_that_works(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("DROP ROLE IF EXISTS aaa_few")
        c.execute("CREATE ROLE aaa_few")
        c.execute("GRANT USAGE ON SCHEMA shop TO aaa_few")
        c.execute("GRANT SELECT ON shop.products TO aaa_few")
    try:
        spec = tmp_path / "m.yaml"
        out = run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "mostgraph", "--no-llm-describe",
                  "-o", str(spec)).output
        labels = yaml.safe_load(spec.read_text(encoding="utf-8"))["labels"]
        assert f"its {len(labels)} labels" in out and "aaa_few 1" in out
        assert "role%3Daaa_few" not in out and "with another role for those" in out  # first by name, but reads one label
        assert f"governed-ontology load --dsn '{database}' --graph mostgraph --source '{database}'\n" in out
        assert "unchanged" in run("load", "--dsn", database, "--graph", "mostgraph", "--source", database).output
        # never guessed: rows and grants of the wrong database would close versions and revoke readers
        assert "Missing option '--source'" in run("load", "--dsn", database, "--graph", "mostgraph", ok=False).output
    finally:
        with psycopg.connect(database, autocommit=True) as c:
            c.execute("DROP OWNED BY aaa_few")
            c.execute("DROP ROLE aaa_few")


def test_quickstart_passes_the_model_to_init(database, tmp_path, monkeypatch):
    from test_describe import Scripted

    import governed_ontology.judge as judge
    client = Scripted({"labels": []}, {"terms": []}, {"rules": [], "metrics": [], "derived": []})
    monkeypatch.setattr(judge, "claude_client", lambda: client)
    # sdk was the default of the removed --llm-backend, and still means the same
    run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "quickllm", "--llm-backend", "sdk",
        "--llm-model", "claude-x-1", "-o", str(tmp_path / "q.yaml"))
    assert client.calls[0]["model"] == "claude-x-1"


def test_load_revokes_a_reader_that_lost_select_in_the_source(database, tmp_path):
    run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "revgraph", "--no-llm-describe",
        "-o", str(tmp_path / "rev.yaml"))
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("SET ROLE finance")
        assert c.execute('SELECT count(*) FROM revgraph."Payments"').fetchone()[0] > 0
        c.execute("RESET ROLE")
        c.execute("REVOKE SELECT ON shop.payments FROM finance")
        c.execute("GRANT SELECT ON shop.payments TO support")  # widening in the source is not copied
    try:
        out = run("load", "--dsn", database, "--source", database, "--graph", "revgraph").output
        assert "revoked SELECT on Payments from ['finance']: it lost SELECT on shop.payments" in out
        assert "PAYMENTS_ORDER from ['finance']" in out
        assert "support can now read shop.payments" in out and "propose a version" in out
        with psycopg.connect(database, autocommit=True) as c:
            c.execute("SET ROLE finance")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute('SELECT count(*) FROM revgraph."Payments"')
            c.execute("RESET ROLE")
            c.execute("SET ROLE support")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute('SELECT count(*) FROM revgraph."Payments"')
        again = run("load", "--dsn", database, "--source", database, "--graph", "revgraph").output
        assert "revoked" not in again  # already closed: nothing more to do
        audited = run("audit", "--dsn", database, "--graph", "revgraph").output  # no leak: exit 0
        assert any(line.startswith("finance") and "over-blocked" in line for line in audited.splitlines())
    finally:
        with psycopg.connect(database, autocommit=True) as c:
            c.execute("GRANT SELECT ON shop.payments TO finance")
            c.execute("REVOKE SELECT ON shop.payments FROM support")
            c.execute("GRANT SELECT (id, order_id) ON shop.payments TO support")


def test_load_names_schema_changes_in_the_source(database, tmp_path):
    spec_file = tmp_path / "sch.yaml"
    run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "schgraph", "--no-llm-describe",
        "-o", str(spec_file))
    fresh = run("load", "--dsn", database, "--source", database, "--graph", "schgraph").output
    assert "not in the spec" not in fresh  # a spec drafted from this source has nothing new to report
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("ALTER TABLE shop.customers ADD COLUMN nickname text")
        c.execute("CREATE TABLE shop.coupons (id int PRIMARY KEY, code text)")
    try:
        added = run("load", "--dsn", database, "--source", database, "--graph", "schgraph").output
        assert "note: shop.customers.nickname is not in the spec" in added
        assert "note: shop.coupons is not in the spec" in added
        with psycopg.connect(database, autocommit=True) as c:
            c.execute("ALTER TABLE shop.products RENAME COLUMN name TO title")
        try:
            gone = run("load", "--dsn", database, "--source", database, "--graph", "schgraph", ok=False)
            assert gone.exit_code == 1 and "Traceback" not in gone.output
            assert "Products reads shop.products.name, which is gone" in gone.output
            assert "init --from-spec" in gone.output
        finally:
            with psycopg.connect(database, autocommit=True) as c:
                c.execute("ALTER TABLE shop.products RENAME COLUMN title TO name")
    finally:
        with psycopg.connect(database, autocommit=True) as c:
            c.execute("ALTER TABLE shop.customers DROP COLUMN nickname")
            c.execute("DROP TABLE shop.coupons")


def test_impact_reads_the_applied_spec_and_the_source_catalog(database, tmp_path):
    run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "impgraph", "--no-llm-describe",
        "-o", str(tmp_path / "imp.yaml"))
    out = run("impact", "--dsn", database, "--graph", "impgraph", "--change", "customers.id").output
    assert "-> Customers (vertex key)" in out and "ORDERS_CUSTOMER (edge endpoint (to))" in out
    gone = run("impact", "--dsn", database, "--graph", "impgraph", "--source", database,
               "--change", "customers.nickname", ok=False)
    assert gone.exit_code == 2 and "unknown column" in gone.output
