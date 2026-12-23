from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from governed_ontology import db, launch, policy
from governed_ontology.audit import _valid
from governed_ontology.introspect import ForeignKey, Table, draft_spec, edge_name, label_name, link_name
from governed_ontology.loader import _key, _payload
from governed_ontology.spec import Spec, SpecError, diff

BASE = {
    "graph": "shopgraph",
    "version": 1,
    "governance": {"approvers": ["owner"], "min_approvals": 2},
    "policy": {"vle_roles": ["admin"]},
    "labels": {
        "Customer": {"kind": "vertex", "source": {"table": "customers", "key": ["id"]},
                     "properties": ["id", "name"], "readers": ["sales"],
                     "row_acl": {"column": "region", "role": "region_{value}"}},
        "Order": {"source": {"table": "orders", "key": ["id"]}, "readers": ["sales"]},
        "PLACED": {"kind": "edge", "source": {"table": "orders", "from": "Order", "to": "Customer",
                   "from_columns": ["id"], "to_columns": ["customer_id"]}, "readers": ["sales"]},
    },
}


def spec(**changes) -> Spec:
    d = Spec.from_dict(BASE).to_dict()
    d.update(changes)
    return Spec.from_dict(d)


def test_round_trip_and_digest():
    s = Spec.from_dict(BASE)
    again = Spec.from_yaml(s.to_yaml())
    assert again.to_dict() == s.to_dict()
    assert again.digest() == s.digest()
    assert s.min_approvals == 2 and s.vle_roles == ["admin"]
    assert s.all_roles() == {"sales", "admin", "owner"}


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d.update(graph="g"), "3\\+ characters"),
    (lambda d: d["labels"]["PLACED"]["source"].update(to="Nope"), "unknown vertex label"),
    (lambda d: d["labels"]["PLACED"]["source"].update(to_columns=[]), "to_columns"),
    (lambda d: d["labels"]["Order"]["source"].pop("key"), "needs source.key"),
    (lambda d: d["labels"]["Order"].update(readers=["bad role"]), "not a plain identifier"),
    (lambda d: d["labels"]["Customer"]["row_acl"].update(role="fixed"), "{value}"),
    (lambda d: d["labels"]["Order"].update(kind="hyperedge"), "vertex or edge"),
    (lambda d: d["governance"].update(min_approvals=0), "min_approvals"),
    (lambda d: d.pop("version"), "integer 'version'"),
])
def test_validation(mutate, message):
    d = Spec.from_dict(BASE).to_dict()
    mutate(d)
    with pytest.raises(SpecError, match=message):
        Spec.from_dict(d)


def test_diff_flags_widening():
    old = Spec.from_dict(BASE)
    new = Spec.from_dict(BASE)
    new.labels["Customer"].readers.append("support")
    new.labels["Customer"].row_acl = None
    new.labels["Order"].readers = []
    new.vle_roles = ["admin", "analyst"]
    changes = {(c.label, c.detail.split()[0]): c.widens_access for c in diff(old, new)}
    assert changes == {
        ("Customer", "readers"): True,
        ("Customer", "row_acl"): True,
        ("Order", "readers"): False,
        ("(policy)", "vle_roles"): True,
    }
    assert diff(old, Spec.from_dict(BASE)) == []
    assert "[ACCESS WIDENED]" in str(diff(old, new)[0])


def test_diff_added_and_removed_labels():
    old = Spec.from_dict(BASE)
    new = Spec.from_dict(BASE)
    del new.labels["PLACED"]
    assert [(c.kind, c.label) for c in diff(old, new)] == [("removed", "PLACED")]
    assert [(c.kind, c.widens_access) for c in diff(new, old)] == [("added", True)]


def test_policy_covers_every_leak_path():
    sql = policy.render(Spec.from_dict(BASE))
    for label in ("Customer", "Order", "PLACED", "_ag_label_vertex", "_ag_label_edge"):
        assert f'CREATE POLICY governed_ontology_read ON "shopgraph"."{label}"' in sql
    assert sql.count("has_table_privilege(tableoid, 'SELECT')") == 2
    assert sql.count("v.id OPERATOR(ag_catalog.=) start_id") == 2  # PLACED and the edge parent
    assert "'age_vle', 'age_vertex_stats', 'age_graph_stats'" in sql
    assert "INSERT INTO governed_ontology.vle_grant (graph, role) VALUES ('shopgraph', 'admin');" in sql
    assert 'GRANT SELECT ON "shopgraph"."Customer" TO "sales";' in sql
    assert "app." not in sql  # no session-setting based access decisions
    assert sql.startswith("-- governed_ontology") and "BEGIN;" in sql
    assert "BEGIN;" not in policy.render(Spec.from_dict(BASE), transaction=False)


def test_quoting():
    assert policy.qi('a"b') == '"a""b"'
    assert policy.ql("o'k") == "'o''k'"


def test_value_normalization():
    assert db.to_agtype_value(Decimal("3")) == 3
    assert db.to_agtype_value(Decimal("3.5")) == 3.5
    assert db.to_agtype_value(date(2026, 1, 2)) == "2026-01-02"
    assert db.to_agtype_value(float("nan")) == "nan"
    assert db.to_agtype_value(b"x") == "b'x'"
    assert db.loads(db.dumps({"b": 1, "a": "é"})) == {"a": "é", "b": 1}


def test_agtype_value_keeps_json_structure():
    # jsonb source columns (lists, objects) stay structured, so readers get a list back, not its repr
    v = [{"type": "Ready", "status": "True", "since": date(2026, 1, 2)}, Decimal("2")]
    assert db.to_agtype_value(v) == [{"type": "Ready", "status": "True", "since": "2026-01-02"}, 2]
    assert db.to_agtype_value({1: (1, 2)}) == {"1": [1, 2]}


def test_payload_and_key():
    s = Spec.from_dict(BASE)
    row = {"id": 1, "name": None, "region": "north"}
    assert _payload(row, s.labels["Customer"]) == {"id": 1, "_acl": "region_north"}
    # a missing ACL value hides the row by default
    assert _payload({"id": 1, "name": "x", "region": None}, s.labels["Customer"]) == {"id": 1, "name": "x", "_acl": ""}
    s.labels["Customer"].row_acl.if_missing = "readers"
    assert _payload({"id": 1, "name": "x", "region": None}, s.labels["Customer"]) == {"id": 1, "name": "x"}
    assert _key([1, Decimal("2")]) == "[1, 2]"


def test_validity_window():
    t = lambda d: datetime(2026, 1, d, tzinfo=UTC)
    p = {"_valid_from": t(2).isoformat(), "_valid_to": t(5).isoformat()}
    assert not _valid(p, t(1)) and _valid(p, t(2)) and _valid(p, t(4)) and not _valid(p, t(5))
    assert _valid({}, t(1))


def test_names():
    assert label_name("order_items") == "OrderItems"
    assert edge_name("orders", ForeignKey("fk", ["customer_id"], "customers", ["id"])) == "ORDERS_CUSTOMER"
    assert edge_name("orders", ForeignKey("fk", ["customer_uid"], "customers", ["uid"])) == "ORDERS_CUSTOMER"
    assert edge_name("orders", ForeignKey("fk", ["customer_no"], "customers", ["no"])) == "ORDERS_CUSTOMER"
    assert edge_name("orders", ForeignKey("fk", ["uid"], "customers", ["uid"])) == "ORDERS_UID"
    assert edge_name("orders", ForeignKey("fk", ["customer_uid"], "customers", ["id"])) == "ORDERS_CUSTOMER_UID"
    assert link_name("course_students") == "COURSE_STUDENTS"
    assert link_name("product-tags") == "PRODUCT_TAGS"


def test_draft_skips_what_it_cannot_map():
    tables = {
        "a": Table("a", ["id", "b_x"], ["id"], [ForeignKey("fk1", ["b_x"], "b", ["x"])], ["r1"]),
        "b": Table("b", ["id", "x"], ["id"]),
        "c": Table("c", ["v"], []),
        "d": Table("d", ["id", "c_v"], ["id"], [ForeignKey("fk2", ["c_v"], "c", ["v"])]),
    }
    s, warnings = draft_spec(tables, "testgraph", "public")
    assert sorted(s.labels) == ["A", "B", "D"]
    assert any("does not reference the primary key" in w for w in warnings)
    assert any("c: no primary key" in w for w in warnings)
    assert any("target c is not a vertex" in w for w in warnings)


def test_backend_lookup():
    from governed_ontology import backend

    assert set(backend.BACKENDS) == {"age", "postgres"}
    with pytest.raises(ValueError, match="unknown graph store 'janusgraph'; known: age, postgres"):
        backend.for_connection(object(), "shopgraph", "janusgraph")
    assert issubclass(backend.PermissionDenied, backend.BackendError)
    assert issubclass(backend.QueryError, backend.BackendError)


def test_identity_changes_flags_a_kept_name_with_another_meaning():
    from governed_ontology.spec import Label, Spec, identity_changes
    old = Spec(graph="g", version=1, schema="s", labels={
        "A": Label("A", "vertex", "a", key=["id"]),
        "E": Label("E", "edge", "e", from_label="A", to_label="A", from_columns=["x"], to_columns=["y"]),
        "Same": Label("Same", "vertex", "same", key=["id"], readers=["r1"]),
    })
    new = Spec(graph="g", version=2, schema="s", labels={
        "A": Label("A", "vertex", "a", key=["uid"]),
        "E": Label("E", "edge", "e", from_label="A", to_label="A", from_columns=["y"], to_columns=["x"]),
        "Same": Label("Same", "vertex", "same", key=["id"], readers=["r2"], properties=["p"]),
    })
    got = identity_changes(old, new)
    assert set(got) == {"A", "E"}
    assert got["A"] == ["key ['id'] -> ['uid']"] and got["E"][0].startswith("endpoints")


def test_identity_changes_counts_the_source_schema():
    from governed_ontology.spec import Label, Spec, identity_changes
    old = Spec(graph="g", version=1, schema="shop", labels={"A": Label("A", "vertex", "a", key=["id"])})
    new = Spec(graph="g", version=2, schema="archive", labels={"A": Label("A", "vertex", "a", key=["id"])})
    assert identity_changes(old, new) == {"A": ["source shop.a -> archive.a"]}


def _carry_tables():
    from governed_ontology.introspect import Table
    return {
        "a": Table("a", ["id", "b_id", "c_id"], ["id"], readers=["r1"]),
        "b": Table("b", ["id"], ["id"], readers=["r1"]),
        "c": Table("c", ["id"], ["id"], readers=["r1"]),
    }


def _carry_spec(labels, **kw):
    return Spec.from_dict({"graph": "ggg", "version": 3, "labels": labels, **kw})


def test_carry_over_matches_by_source_and_keeps_hand_added_edges():
    from governed_ontology.carry import carry_over
    v = lambda t: {"source": {"table": t, "key": ["id"]}, "readers": ["r1"]}  # noqa: E731
    e = lambda f, t, fc, tc: {"kind": "edge", "readers": ["r1"],  # noqa: E731
                              "source": {"table": "a", "from": f, "to": t, "from_columns": fc, "to_columns": tc}}
    draft = _carry_spec({"A": v("a"), "B": v("b"), "C": v("c"),
                         "A_B": e("A", "B", ["id"], ["b_id"]), "A_C": e("A", "C", ["id"], ["c_id"])})
    reviewed = _carry_spec({"Alpha": v("a"), "B": v("b"),
                            "HAS_ALPHA": e("B", "Alpha", ["b_id"], ["id"]),          # flipped by review
                            "LINKS": e("Alpha", "B", ["id"], ["id"])},               # added by hand
                           exclude=["a:c_id"])
    res = carry_over(draft, reviewed, _carry_tables())
    s = res.spec
    assert s.version == 4 and set(s.labels) == {"Alpha", "B", "C", "HAS_ALPHA", "LINKS"}
    assert (s.labels["HAS_ALPHA"].from_label, s.labels["HAS_ALPHA"].to_label) == ("B", "Alpha")
    assert res.new == ["C"] and res.excluded == ["A_C (a:c_id)"]
    assert any("LINKS: not drafted" in n for n in res.notes)

    # a source column gone drops the edge; a drafted name a reviewed label already uses gets a suffix
    tables = _carry_tables()
    tables["a"].columns.remove("b_id")
    draft.labels.pop("A_B")
    renamed = _carry_spec({"C": v("a"), "B": v("b"), "HAS_ALPHA": e("B", "C", ["b_id"], ["id"])})
    res = carry_over(draft, renamed, tables)
    assert res.dropped == ["HAS_ALPHA (source columns are gone)"] and "C_" in res.spec.labels
    assert res.spec.labels["A_C"].to_label == "C_"


def test_exclude_must_be_strings():
    with pytest.raises(SpecError, match="exclude"):
        _carry_spec({}, exclude=[{"table": "a"}])
    old, new = _carry_spec({}), _carry_spec({}, exclude=["a"])
    assert [c.label for c in diff(old, new)] == ["(exclude)"] and "exclude" not in old.to_dict()


def test_renamed_from_is_checked_and_translates_endpoints():
    from governed_ontology.spec import identity_changes
    v = lambda t, **kw: {"source": {"table": t, "key": ["id"]}, **kw}  # noqa: E731
    e = {"kind": "edge", "source": {"table": "a", "from": "A", "to": "B", "from_columns": ["id"], "to_columns": ["b"]}}
    old = _carry_spec({"A": v("a"), "B": v("b"), "E": e})
    new = _carry_spec({"A": v("a"), "Bee": v("b", renamed_from="B"),
                       "E": {**e, "source": {**e["source"], "to": "Bee"}}})
    assert identity_changes(old, new) == {}
    assert [str(c) for c in diff(old, new)] == ["renamed  Bee: from B, history kept"]
    moved = _carry_spec({"A": v("a"), "Bee": v("c", renamed_from="B"),
                         "E": {**e, "source": {**e["source"], "to": "Bee"}}})
    assert identity_changes(old, moved) == {"Bee": ["source public.b -> public.c"]}
    with pytest.raises(SpecError, match="still a label"):
        _carry_spec({"A": v("a"), "B": v("b", renamed_from="A")})
    with pytest.raises(SpecError, match="more than one"):
        _carry_spec({"X": v("a", renamed_from="Z"), "Y": v("b", renamed_from="Z")})


def test_a_version_starts_at_its_change_time_only_when_that_is_in_order():
    from datetime import UTC
    from datetime import datetime as dt

    from governed_ontology.loader import LoadStats, _instant, _start
    load = dt(2026, 2, 1, tzinfo=UTC)
    assert _instant(date(2026, 1, 3)) == dt(2026, 1, 3, tzinfo=UTC)
    assert _instant(dt(2026, 1, 3, 4)) == dt(2026, 1, 3, 4, tzinfo=UTC) and _instant("x") is None
    s = LoadStats()
    prev = {"_valid_from": "2026-01-10T00:00:00+00:00"}
    assert _start(s, "L", dt(2026, 1, 20, tzinfo=UTC), prev, load) == dt(2026, 1, 20, tzinfo=UTC)
    assert _start(s, "L", dt(2026, 1, 10, tzinfo=UTC), prev, load) == load  # not after the version it replaces
    assert _start(s, "L", dt(2026, 3, 1, tzinfo=UTC), None, load) == load  # later than the load
    assert _start(s, "L", dt(2026, 1, 5, tzinfo=UTC), prev, load, count=False) == load
    assert s.valid_from_fallback == {"L": 2} and s.as_dict()["valid_from_fallback"] == {"L": 2}
    assert "valid_from_fallback" not in LoadStats().as_dict()


def test_a_reviewed_vertex_that_is_dropped_does_not_come_back_wider():
    from governed_ontology.carry import carry_over
    tables = _carry_tables()
    tables["a"].readers = ["r1", "r2"]
    draft = _carry_spec({"A": {"source": {"table": "a", "key": ["id"]}, "readers": ["r1", "r2"],
                               "properties": ["id", "b_id", "c_id"]}})
    reviewed = _carry_spec({"A": {"source": {"table": "a", "key": ["id"]}, "readers": ["r1"], "properties": ["id"],
                                  "row_acl": {"column": "region", "role": "r_{value}"}}})  # region is gone
    res = carry_over(draft, reviewed, tables)
    assert "A" not in res.spec.labels and res.new == []
    assert res.dropped == ["A (source a lost a key or row ACL column)"]
    assert any("not drafted again" in n for n in res.notes)


def inheriting(**acl) -> dict:
    """BASE with Order taking its row ACL from the Customer at the end of PLACED."""
    d = Spec.from_dict(BASE).to_dict()
    d["labels"]["Order"]["row_acl"] = {"from": "PLACED", **acl}
    return d


def test_row_acl_from_round_trips():
    s = Spec.from_dict(inheriting())
    acl = s.labels["Order"].row_acl
    assert (acl.from_edge, acl.column, acl.if_missing) == ("PLACED", None, "deny")
    assert Spec.from_yaml(s.to_yaml()).to_dict() == s.to_dict()
    assert s.to_dict()["labels"]["Order"]["row_acl"] == {"from": "PLACED"}
    readers = Spec.from_dict(inheriting(if_missing="readers"))
    assert readers.to_dict()["labels"]["Order"]["row_acl"] == {"from": "PLACED", "if_missing": "readers"}


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["labels"]["Order"]["row_acl"].update(column="region", role="r_{value}"), "either column or from"),
    (lambda d: d["labels"]["Order"]["row_acl"].update({"from": "NOPE"}), "not an edge label"),
    (lambda d: d["labels"]["Customer"].update(row_acl={"from": "PLACED"}), "must start at Customer"),
    (lambda d: d["labels"]["Customer"].pop("row_acl"), "has no row_acl column"),
    (lambda d: d["labels"]["Order"]["row_acl"].update(if_missing="maybe"), "deny or readers"),
    (lambda d: d["labels"]["PLACED"]["source"].update(table="order_customers"), "not a link table"),
])
def test_row_acl_from_validation(mutate, message):
    d = inheriting()
    mutate(d)
    with pytest.raises(SpecError, match=message):
        Spec.from_dict(d)


def test_row_acl_from_rejects_a_parent_that_inherits_too():
    d = inheriting()
    d["labels"]["Item"] = {"source": {"table": "items", "key": ["id"]}, "readers": ["sales"],
                           "row_acl": {"from": "OF_ORDER"}}
    d["labels"]["OF_ORDER"] = {"kind": "edge", "source": {"table": "items", "from": "Item", "to": "Order",
                               "from_columns": ["id"], "to_columns": ["order_id"]}, "readers": ["sales"]}
    with pytest.raises(SpecError, match="has no row_acl column"):
        Spec.from_dict(d)


def test_diff_flags_a_switch_to_an_inherited_row_acl_as_widening():
    old = Spec.from_dict(BASE)
    old.labels["Order"].row_acl = None
    new = Spec.from_dict(inheriting())
    assert [(c.label, c.widens_access) for c in diff(old, new)] == [("Order", False)]
    assert "from PLACED" in str(diff(old, new)[0])
    assert [(c.label, c.widens_access) for c in diff(new, old)] == [("Order", True)]
    to_column = Spec.from_dict(BASE)
    to_column.labels["Order"].row_acl = to_column.labels["Customer"].row_acl
    assert [c.widens_access for c in diff(new, to_column)] == [True]


def test_payload_takes_the_inherited_acl():
    s = Spec.from_dict(inheriting())
    order = s.labels["Order"]
    assert _payload({"id": 1}, order, inherited="region_north") == {"_acl": "region_north"}
    assert _payload({"id": 1}, order, inherited="") == {"_acl": ""}       # the parent is denied to all
    assert _payload({"id": 1}, order, inherited=None) == {}                # the parent is open to readers
    assert _payload({"id": 1}, order) == {"_acl": ""}                      # no parent: if_missing deny
    open_ = Spec.from_dict(inheriting(if_missing="readers")).labels["Order"]
    assert _payload({"id": 1}, open_) == {}


# ---- meaning and terms ------------------------------------------------
def _with(meaning=None, terms=None, **labels):
    import copy
    d = copy.deepcopy(BASE)
    if meaning is not None:
        d["labels"]["Customer"]["meaning"] = meaning
    if terms is not None:
        d["terms"] = terms
    for name, ld in labels.items():
        d["labels"][name] = ld
    return d


def _term(definition, labels, **kw):
    return {"revenue": {"name": "Revenue", "definition": definition, "labels": labels, **kw}}


def test_meaning_and_terms_round_trip_and_old_digest_kept():
    plain = Spec.from_dict(BASE)
    s = Spec.from_dict(_with({"description": "a buyer", "synonyms": ["client"],
                              "properties": {"name": "full name"}, "by": "llm:x"},
                             _term("sum over Order", ["Order"], expr="sum(amount)")))
    assert Spec.from_yaml(s.to_yaml()).to_dict() == s.to_dict()
    assert s.labels["Customer"].meaning.properties == {"name": "full name"}
    assert s.terms["revenue"].labels == ["Order"] and s.terms["revenue"].expr == "sum(amount)"
    assert "meaning" not in plain.to_dict()["labels"]["Customer"] and "terms" not in plain.to_dict()
    assert Spec.from_dict(plain.to_dict()).digest() == plain.digest()
    assert Spec.from_dict(_with({"by": "llm:x"})).digest() == plain.digest()  # empty meaning left out


@pytest.mark.parametrize("bad, msg", [
    ({"properties": {"nope": "x"}}, "not a property"),
    ({"description": "x" * 1001}, "1000"),
    ({"synonyms": ["s"] * 21}, "20"),
    ({"colour": "red"}, "meaning may only hold"),
    ({"synonyms": "client"}, "list"),
])
def test_meaning_is_checked(bad, msg):
    with pytest.raises(SpecError, match=msg):
        Spec.from_dict(_with(bad))


@pytest.mark.parametrize("terms, msg", [
    (_term("x", []), "at least one label"),
    (_term("x", ["Ghost"]), "unknown label Ghost"),
    (_term("orders of all customers", ["Order"]), r"mentions \['Customer'\]"),
    (_term("x", ["Order"], expr="y" * 2001), "2000"),
    (_term("", ["Order"]), "definition"),
    ({"bad key": {"name": "n", "definition": "d", "labels": ["Order"]}}, "identifier"),
])
def test_terms_are_checked(terms, msg):
    with pytest.raises(SpecError, match=msg):
        Spec.from_dict(_with(terms=terms))


@pytest.mark.parametrize("definition", ["Order의 합계", "sum of \"Order\" rows", "OrderArchive", "all orders"])
def test_term_text_matching_accepts_these(definition):
    # Korean particle and quotes still name Order (listed); OrderArchive is another word;
    # the table name orders needs only the vertex Order, not the edge PLACED that also reads it
    Spec.from_dict(_with(terms=_term(definition, ["Order"])))


def test_term_names_a_label_the_spec_renamed():
    d = _with(terms=_term("x", ["Old"]))
    d["labels"]["Customer"]["renamed_from"] = "Old"
    with pytest.raises(SpecError, match="unknown label Old"):
        Spec.from_dict(d)


def test_mentioned_labels():
    from governed_ontology.spec import mentioned_labels
    s = Spec.from_dict(BASE)
    assert mentioned_labels("PLACED by customers", s) == {"PLACED", "Customer"}
    assert mentioned_labels("placed_at column", s) == set()


def test_diff_reports_meaning_and_terms():
    old = Spec.from_dict(_with({"description": "a buyer", "properties": {"name": "full name"}},
                               {"revenue": {"name": "Revenue", "definition": "sum", "labels": ["Order", "Customer"]},
                                "gone": {"name": "Gone", "definition": "x", "labels": ["Order"]}}))
    new = Spec.from_dict(_with({"description": "a paying buyer", "synonyms": ["client"],
                                "properties": {"name": "legal name"}},
                               {"revenue": {"name": "Revenue", "definition": "sum", "labels": ["Order"]},
                                "late": {"name": "Late", "definition": "y", "expr": "z", "labels": ["Order"]}}))
    changes = {str(c).split("  [")[0].strip(): c for c in diff(old, new)}
    assert "changed  Customer: meaning: description, synonyms, properties[name]" in changes
    assert "added    term late: labels=['Order']" in changes
    assert "removed  term gone: labels=['Order']" in changes
    shrink = changes["changed  term revenue: labels ['Order', 'Customer'] -> ['Order']"]
    assert shrink.widens_access
    assert not changes["changed  Customer: meaning: description, synonyms, properties[name]"].widens_access
    edited = Spec.from_dict(_with(terms={"revenue": {"name": "Revenue", "definition": "total", "expr": "e",
                                                     "labels": ["Order", "Customer"]}}))
    base = Spec.from_dict(_with(terms={"revenue": {"name": "Revenue", "definition": "sum",
                                                   "labels": ["Order", "Customer"]}}))
    [c] = diff(base, edited)
    assert str(c).strip() == "changed  term revenue: definition, expr" and not c.widens_access


def _carry_v(t, **kw):
    return {"source": {"table": t, "key": ["id"]}, "readers": ["r1"], **kw}


def test_carry_keeps_meaning_and_drops_gone_properties():
    from governed_ontology.carry import carry_over
    draft = _carry_spec({"A": _carry_v("a", properties=["id", "b_id"]), "B": _carry_v("b")})
    reviewed = _carry_spec({"Alpha": _carry_v("a", properties=["id", "b_id"], meaning={
        "description": "an a", "properties": {"id": "the key", "b_id": "points at b"}, "by": "human"})})
    tables = _carry_tables()
    tables["a"].columns.remove("b_id")
    s = carry_over(draft, reviewed, tables).spec
    assert s.labels["Alpha"].meaning.to_dict() == {"description": "an a", "properties": {"id": "the key"},
                                                   "by": "human"}


def test_carry_keeps_the_store():
    from governed_ontology.carry import carry_over
    for store in ("neo4j", "postgres", None):
        reviewed = _carry_spec({"A": _carry_v("a")}, **({"store": store} if store else {}))
        assert carry_over(_carry_spec({"A": _carry_v("a")}), reviewed, _carry_tables()).spec.store == store


def test_carry_drops_terms_whose_label_is_gone():
    from governed_ontology.carry import carry_over
    draft = _carry_spec({"A": _carry_v("a"), "B": _carry_v("b"), "C": _carry_v("c")})
    reviewed = _carry_spec({"Alpha": _carry_v("a"), "C": _carry_v("zzz")}, terms={
        "kept": {"name": "Kept", "definition": "on Alpha", "labels": ["Alpha"]},
        "lost": {"name": "Lost", "definition": "on that one", "labels": ["Alpha", "C"]}})
    res = carry_over(draft, reviewed, _carry_tables())
    assert list(res.spec.terms) == ["kept"]
    # C is drafted again from table c under the same name, but the term meant the reviewed C on zzz
    assert "term lost (label C is gone)" in res.dropped


def test_carry_narrows_a_term_that_names_a_newly_drafted_label():
    from governed_ontology.carry import carry_over
    draft = _carry_spec({"A": _carry_v("a"), "Beta": _carry_v("b")})
    reviewed = _carry_spec({"Alpha": _carry_v("a")}, terms={
        "t": {"name": "T", "definition": "Alpha rows joined to Beta", "labels": ["Alpha"]}})
    res = carry_over(draft, reviewed, _carry_tables())
    assert res.spec.terms["t"].labels == ["Alpha", "Beta"]
    assert any("term t now also needs ['Beta']" in n for n in res.notes)


# ---- final review fixes ------------------------------------------------
def test_label_meaning_may_not_name_other_labels():
    with pytest.raises(SpecError, match=r"label Customer: meaning mentions \['Order'\]"):
        Spec.from_dict(_with({"description": "buys things, see Order"}))
    with pytest.raises(SpecError, match="mentions"):
        Spec.from_dict(_with({"properties": {"name": "as printed on orders"}}))
    d = _with()
    d["labels"]["PLACED"]["meaning"] = {"description": "the Customer who placed an Order"}  # its own ends
    Spec.from_dict(d)


def test_term_key_is_checked_like_its_text():
    with pytest.raises(SpecError, match=r"mentions \['Customer'\]"):
        Spec.from_dict(_with(terms={"Customer": {"name": "n", "definition": "d", "labels": ["Order"]}}))


def test_label_names_match_case_sensitively_and_tables_do_not():
    from governed_ontology.spec import mentioned_labels
    d = _with()
    d["labels"]["HAS"] = {"kind": "edge", "readers": ["sales"], "source": {
        "table": "orders", "from": "Order", "to": "Customer", "from_columns": ["id"], "to_columns": ["customer_id"]}}
    s = Spec.from_dict(d)
    assert mentioned_labels("each customer who has an order", s) == set()
    assert mentioned_labels("HAS edges and ORDERS", s) == {"HAS", "Order"}
    Spec.from_dict({**d, "terms": _term("customers who has orders", ["Customer", "Order"])})


def test_mentioned_labels_finds_a_link_table_only_an_edge_reads():
    from governed_ontology.spec import mentioned_labels
    d = _with()
    d["labels"]["CONTAINS"] = {"kind": "edge", "readers": ["sales"], "source": {
        "table": "order_items", "from": "Order", "to": "Customer", "from_columns": ["order_id"],
        "to_columns": ["customer_id"]}}
    s = Spec.from_dict(d)
    assert mentioned_labels("rows of order_items", s) == {"CONTAINS"}
    assert mentioned_labels("all orders", s) == {"Order"}  # PLACED reads orders too, but Order owns it


def test_diff_follows_a_renamed_label_in_terms_and_ignores_order():
    old = Spec.from_dict(_with(terms=_term("sum", ["Order", "Customer"])))
    d = _with(terms=_term("sum", ["Buyer", "Order"]))
    d["labels"]["Buyer"] = {**d["labels"].pop("Customer"), "renamed_from": "Customer"}
    d["labels"]["PLACED"]["source"]["to"] = "Buyer"
    assert [str(c) for c in diff(old, Spec.from_dict(d)) if c.label.startswith("term")] == []
    reordered = Spec.from_dict(_with(terms=_term("sum", ["Customer", "Order"])))
    assert diff(old, reordered) == []


@pytest.mark.parametrize("prefix, extras, start", [
    ("/usr/local", [], "governed-ontology"),
    ("/home/ada/.local/share/uv/tools/governed-ontology", ["pymysql"], "governed-ontology"),  # uv tool install
    ("/home/ada/.cache/uv/archive-v0/9TBsPhgHBIkY3lfi", [], "uvx governed-ontology"),
    ("/home/ada/.cache/uv/archive-v0/9TBsPhgHBIkY3lfi", ["pymysql", "neo4j"],
     "uvx --from 'governed-ontology[mariadb,neo4j]' governed-ontology"),
])
def test_printed_commands_start_the_way_this_one_was_started(prefix, extras, start, monkeypatch):
    monkeypatch.setattr("sys.prefix", prefix)
    monkeypatch.setattr(launch, "find_spec", lambda module: module in extras)
    assert launch.command() == start


def test_helm_chart_installs_this_release():
    from pathlib import Path

    import yaml

    import governed_ontology
    chart_file = Path(__file__).resolve().parents[1] / "charts/governed-ontology/Chart.yaml"
    chart = yaml.safe_load(chart_file.read_text(encoding="utf-8"))
    assert chart["appVersion"] == governed_ontology.__version__  # the image tag the chart pulls by default


def test_the_docs_name_this_release_of_the_image():
    import re

    import governed_ontology
    guides = sorted((Path(__file__).resolve().parents[1] / "docs").glob("guide*.md"))
    if not guides:
        pytest.skip("the sdist has no guides")
    for guide in guides:
        tags = re.findall(r"ghcr\.io/workdd/governed-ontology:([\w.]+)", guide.read_text(encoding="utf-8"))
        assert tags and set(tags) == {governed_ontology.__version__}, guide.name


def test_an_error_the_user_can_fix_is_one_line_without_the_address():
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    from governed_ontology.failures import explain
    with pytest.raises(psycopg.Error) as e:
        conninfo_to_dict("postgres//ada:s3cret@db/shop")
    assert "cannot be read" in explain(e.value) and "s3cret" not in explain(e.value)
    # no pattern matches a server that speaks another language: its own words are shown
    assert "Passwort" in explain(psycopg.OperationalError("FATAL: Passwort-Authentifizierung\nfehlgeschlagen"))
    assert "\n" not in explain(psycopg.OperationalError("a\nb"))
    assert "superuser" in explain(psycopg.errors.InsufficientPrivilege("permission denied for schema ag_catalog"))
    assert explain(psycopg.errors.SyntaxError("syntax error")) is None and explain(KeyError("x")) is None


def test_schema_changes_respect_exclude():
    from governed_ontology.introspect import source_schema_changes
    tables = {
        "a": Table("a", ["id", "name", "secret", "note"], ["id"]),
        "logs": Table("logs", ["id"], ["id"]),
        "tmp": Table("tmp", ["id"], ["id"]),
    }
    spec, _ = draft_spec({"a": Table("a", ["id", "name"], ["id"], readers=["r1"])}, "ggg", "src")
    spec.exclude = ["logs", "a:secret"]
    gone, new = source_schema_changes(spec, tables)
    assert gone == [] and new == ["src.a.note", "src.tmp"]
    del tables["a"]
    gone, _ = source_schema_changes(spec, tables)
    assert gone == ["A reads src.a, which is gone"]


def test_text_files_are_read_and_written_as_utf8():
    """Specs and fixtures must not depend on the locale (cp949 on Korean Windows, ASCII under LC_ALL=C)."""
    import ast
    root = Path(__file__).resolve().parents[1]
    loose = []
    for p in [*root.glob("src/**/*.py"), *root.glob("tests/*.py"), *root.glob("bench/**/*.py"),
              *root.glob("demos/**/*.py")]:
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
                continue
            f = node.func
            text_io = isinstance(f, ast.Attribute) and f.attr in ("read_text", "write_text")
            if isinstance(f, ast.Name) and f.id == "open":
                mode = node.args[1] if len(node.args) > 1 else next(
                    (k.value for k in node.keywords if k.arg == "mode"), None)
                text_io = not (isinstance(mode, ast.Constant) and "b" in str(mode.value))
            if text_io:
                loose.append(f"{p.relative_to(root)}:{node.lineno}")
    assert loose == []


def test_korean_spec_round_trips_under_an_ascii_locale(tmp_path):
    import os
    import subprocess
    import sys

    from governed_ontology.spec import Meaning, Term
    spec = Spec.from_dict(BASE)
    first = next(iter(spec.labels.values()))
    first.meaning = Meaning(description="결제를 마친 주문", synonyms=["주문"])
    spec.terms = {"paid": Term("paid", "결제 완료 주문", "결제 행이 있는 주문", [first.name])}
    f = tmp_path / "spec.yaml"
    f.write_text(spec.to_yaml(), encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C", "LANG": "C"}
    code = ("import sys; from governed_ontology.spec import Spec; s = Spec.load(sys.argv[1]); "
            "l = next(iter(s.labels.values())); "
            "sys.stdout.buffer.write((l.meaning.description + '|' + s.terms['paid'].name).encode('utf-8'))")
    out = subprocess.run([sys.executable, "-c", code, str(f)], env=env, capture_output=True)
    assert out.returncode == 0, out.stderr.decode(errors="replace")
    assert out.stdout.decode("utf-8") == "결제를 마친 주문|결제 완료 주문"


def test_readme_status_names_no_release():
    """The maturity marker stays; a release number there goes stale with the next release."""
    import re
    root = Path(__file__).resolve().parents[1]
    for name in ("README.md", "README.ko.md", "README.zh-CN.md"):
        status = next(l for l in (root / name).read_text(encoding="utf-8").splitlines()
                      if re.match(r"\*\*(Status|상태|状态)", l))
        assert "alpha" in status or "알파" in status
        assert not re.search(r"\b0\.\d+", status), f"{name}: {status[:60]}"


def test_the_sdist_holds_every_demo_folder_the_tests_read():
    """The sdist ships tests/, so it must ship the demo files they open (0.10.0 left out demos/notes)."""
    import re
    import tomllib
    root = Path(__file__).resolve().parents[1]
    include = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"][
        "targets"]["sdist"]["include"]
    used = {m for p in root.glob("tests/*.py")
            for m in re.findall(r"demos/[a-z0-9_]+", p.read_text(encoding="utf-8"))}
    assert used and used <= set(include)
    assert "docs/blog" in include  # test_blog.py renders the posts with docs/blog/build.py
