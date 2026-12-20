"""governed-ontology impact: what in the approved spec depends on a source column."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from governed_ontology.cli import main
from governed_ontology.impact import impact
from governed_ontology.introspect import Table
from governed_ontology.spec import Spec

ROOT = Path(__file__).resolve().parents[1]
SHOP = Spec.load(ROOT / "examples/shop/ontology.yaml")
NOTES = Spec.load(ROOT / "examples/notes/ontology.yaml")


def kinds(report):
    return {(d["target"], d["kind"]) for d in report["dependencies"]}


def test_a_mapped_property_reaches_its_label_meaning_and_terms_that_name_it():
    r = impact(SHOP, "customers.email")
    assert r["status"] == "dependencies" and r["resolved"] == "shop.customers.email"
    assert ("Customers.email", "property") in kinds(r)
    assert ("Customers.email", "meaning") in kinds(r)
    assert all(d["reason"] for d in r["dependencies"])


def test_a_term_that_names_the_property_depends_on_it_and_one_that_only_reads_the_label_may():
    r = impact(SHOP, "orders.quantity")
    assert ("units_sold", "term") in kinds(r)
    units = next(d for d in r["dependencies"] if d["target"] == "units_sold")
    assert units["via"] == "Orders.quantity" and "quantity" in units["reason"]
    assert ("paid_orders", "term (reads the label)") in kinds(r)


def test_a_row_acl_column_reaches_the_labels_that_inherit_it():
    r = impact(NOTES, "note.team")
    assert ("Note", "row ACL") in kinds(r)
    passage = next(d for d in r["dependencies"] if d["target"] == "Passage")
    assert passage["kind"] == "inherited row ACL" and passage["via"] == "Note"
    assert "PASSAGE_NOTE" in passage["reason"]


def test_a_key_column_reaches_the_edges_that_point_at_the_label():
    r = impact(SHOP, "customers.id")
    assert ("Customers", "vertex key") in kinds(r)
    assert ("ORDERS_CUSTOMER", "edge endpoint (to)") in kinds(r)
    assert ("ORDERS_CUSTOMER", "edge endpoint (to)") in kinds(impact(SHOP, "orders.customer_id"))
    assert ("ORDERS_CUSTOMER", "edge endpoint (from)") in kinds(impact(SHOP, "orders.id"))


def test_valid_time_column():
    assert ("Note", "valid_from") in kinds(impact(NOTES, "note.updated_at"))


def test_statuses_tell_none_unknown_and_ambiguous_apart():
    assert impact(SHOP, "customers.nickname")["status"] == "no known dependencies"
    tables = {"customers": Table("customers", ["id", "name", "region", "email"], ["id"])}
    assert impact(SHOP, "customers.nickname", tables)["status"] == "unknown column"
    assert impact(SHOP, "coupons.code")["status"] == "unknown table"
    amb = impact(SHOP, "id")
    assert amb["status"] == "ambiguous" and "shop.customers.id" in amb["candidates"]
    assert impact(SHOP, "email")["resolved"] == "shop.customers.email"
    assert impact(SHOP, "other.customers.email")["status"] == "unknown table"
    assert impact(SHOP, "shop.customers.email")["status"] == "dependencies"
    for r in (impact(SHOP, "customers.email"), impact(SHOP, "customers.nickname")):
        assert "queries outside the spec" in " ".join(r["not_covered"])


def test_cli_prints_a_tree_and_json(tmp_path):
    spec = str(ROOT / "examples/notes/ontology.yaml")
    out = CliRunner().invoke(main, ["impact", "--spec", spec, "--change", "note.team"])
    assert out.exit_code == 0, out.output
    lines = out.output.splitlines()
    assert lines[0] == "notes.note.team"
    assert any(l.strip().startswith("-> Note (row ACL") for l in lines)
    assert any(l.startswith("     -> Passage (inherited row ACL") for l in lines)
    j = CliRunner().invoke(main, ["impact", "--spec", spec, "--change", "note.team", "--json"])
    assert json.loads(j.output)["status"] == "dependencies"
    bad = CliRunner().invoke(main, ["impact", "--spec", spec, "--change", "nope.col"])
    assert bad.exit_code == 2 and "unknown table" in bad.output


@pytest.mark.parametrize("change", ["", "a.b.c.d", "customers."])
def test_malformed_input(change):
    with pytest.raises(ValueError):
        impact(SHOP, change)
