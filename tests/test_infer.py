import json
from types import SimpleNamespace

import pytest

from governed_ontology import db, infer, introspect
from governed_ontology.infer import Candidate, Naming, Options, Verdict
from governed_ontology.introspect import Table
from governed_ontology.judge import ClaudeJudge, ClaudeNamer, naming_prompt, prompt
from governed_ontology.spec import Spec, diff


class FakeJudge:
    """Says yes to written_by -> customers only."""

    def __init__(self):
        self.seen = []

    def judge(self, c, child, parent, samples):
        self.seen.append((c.child, c.column, c.parent, samples))
        ok = (c.column, c.parent) == ("written_by", "customers")
        return Verdict(ok, 0.9 if ok else 0.2, "names agree" if ok else "coincidence", "fake")


SHOP_NAMING = Naming(column_patterns=["{table}_{key}"], aliases={"product": "products", "customer": "customers"})


def test_naming_is_the_only_source_of_name_matches():
    n = Naming(table_prefixes=["tb_"], column_patterns=["{table}_{key}", "{table}_cd", "{key}"],
               aliases={"cust": "tb_customer"})
    for col in ("customer_no", "cust_no", "CUST_NO", "tb_customer_no", "cust_cd"):
        assert n.match(col, "tb_customer", "no", False), col
    assert n.match("customers_no", "tb_customer", "no", False) is None  # nothing is pluralized or singularized
    assert n.match("cust_no", "tb_customer", "NO", False) == "{table}_{key}"  # case is ignored
    # a pattern without {table} only fits a key name that one table owns
    assert n.match("raceId", "races", "raceId", True) == "{key}"
    assert n.match("raceId", "races", "raceId", False) is None
    # no naming, no name matches
    assert Naming().match("product_id", "products", "id", True) is None and not Naming()


def test_naming_is_cleaned_against_the_tables():
    tables = {"tb_customer": _t("tb_customer", {"no": "integer"}, ["no"])}
    patterns = ["{table}_{key}", "{tbl}_id", "{table}-x", "no_placeholder", "{table}_{key}"]
    n, dropped = Naming(table_prefixes=["tb_", "", "tb_"], column_patterns=patterns,
                        aliases={"cust": "TB_CUSTOMER", "acct": "tb_account"}).cleaned(tables)
    assert n.column_patterns == ["{table}_{key}"] and n.table_prefixes == ["tb_"]
    assert n.aliases == {"cust": "tb_customer"}
    assert len(dropped) == 4 and any("tb_account" in d for d in dropped)


@pytest.mark.integration
def test_infer_on_shop(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        judge = FakeJudge()
        cands = infer.infer(conn, "shop", tables, Options(judge=judge, naming=SHOP_NAMING))
        spec, _ = introspect.draft_spec(tables, "shopgraph", "shop")
        added = infer.add_to_spec(spec, tables, cands)

    by = {(c.child, c.column, c.parent): c for c in cands}
    product = by[("reviews", "product_id", "products")]
    assert product.method == "name_rule" and product.accepted and product.inclusion == 1.0
    ref = by[("reviews", "written_by", "customers")]
    assert ref.method == "value_only" and ref.accepted and ref.verdict.judge == "fake"
    # the same values also fit reviews.id, but written_by equals its own row's id in 3 of 4 rows: not even judged
    self_ref = by[("reviews", "written_by", "reviews")]
    assert not self_ref.accepted and self_ref.reason.startswith("equals its own row's id in 75% of rows")
    assert ("reviews", "written_by", "reviews", None) not in judge.seen
    # declared foreign keys are not candidates; quantity has too few values for a name-less guess
    assert ("orders", "customer_id", "customers") not in by
    assert not by[("orders", "quantity", "customers")].accepted
    assert all(samples is None for *_, samples in judge.seen)  # no data sent by default

    assert sorted(added) == ["REVIEWS_PRODUCT", "REVIEWS_WRITTEN_BY"]
    edge = spec.labels["REVIEWS_PRODUCT"]
    assert (edge.from_label, edge.to_label, edge.from_columns, edge.to_columns) == ("Reviews", "Products", ["id"], ["product_id"])
    assert edge.inferred == {"method": "name_rule", "inclusion": 1.0, "values_checked": 2, "pattern": "{table}_{key}"}
    assert spec.labels["REVIEWS_WRITTEN_BY"].inferred["confidence"] == 0.9

    again = Spec.from_yaml(spec.to_yaml())
    assert again.labels["REVIEWS_PRODUCT"].inferred == edge.inferred
    base, _ = introspect.draft_spec(tables, "shopgraph", "shop")
    flagged = [str(c) for c in diff(base, again)]
    assert len(flagged) == 2 and all("[INFERRED]" in f for f in flagged)


@pytest.mark.integration
def test_judge_words_stay_out_of_the_reason(database):
    class No(FakeJudge):
        def judge(self, c, child, parent, samples):
            return Verdict(False, 0.2, "the model's own words", "fake")
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        cands = infer.infer(conn, "shop", tables, Options(judge=No(), naming=SHOP_NAMING))
    ref = next(c for c in cands if (c.column, c.parent) == ("written_by", "customers"))
    assert not ref.accepted and ref.reason == "judge: not related (confidence 0.20)"
    assert ref.verdict.reason == "the model's own words"  # kept in the evidence only


@pytest.mark.integration
def test_without_judge_value_only_is_left_out(database):
    """Only a judge can accept a name-less candidate, so without one its values are not even read."""
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        calls = []
        orig = infer.measure
        infer.measure = lambda *a, **k: (calls.append(a[2]), orig(*a, **k))[1]
        try:
            cands = infer.infer(conn, "shop", tables, Options(naming=SHOP_NAMING))
        finally:
            infer.measure = orig
    ref = next(c for c in cands if (c.column, c.parent) == ("written_by", "customers"))
    assert not ref.accepted and ref.reason == infer.NOT_CHECKED and ref.distinct == 0
    assert calls and all(c.method == "name_rule" for c in calls)


@pytest.mark.integration
def test_samples_only_when_asked(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        judge = FakeJudge()
        infer.infer(conn, "shop", tables, Options(judge=judge, send_samples=True))
    sent = [s for (_, col, parent, s) in judge.seen if (col, parent) == ("written_by", "customers")]
    assert sorted(sent[0]) == ["1", "2", "3"]


@pytest.mark.integration
def test_inferred_edges_load_and_respect_access(database):
    from governed_ontology import loader
    from governed_ontology.cli import apply_spec
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        spec, _ = introspect.draft_spec(tables, "shopgraph", "shop")
        infer.add_to_spec(spec, tables, infer.infer(conn, "shop", tables, Options(judge=FakeJudge(), naming=SHOP_NAMING)))
        apply_spec(conn, spec)
        loader.load(conn, conn, spec)
        with conn.transaction(), db.as_role(conn, "support"):
            rows = db.cypher(conn, "shopgraph", "MATCH (r:Reviews)-[:REVIEWS_PRODUCT]->(p) RETURN p.name", ["x"])
        assert sorted(str(r[0]) for r in rows) == ['"Kettle"', '"Kettle"', '"Teapot"', '"Teapot"']


def tables_for_prompt():
    child = Table("reviews", ["id", "written_by"], ["id"],
                  column_types={"id": ("integer", "N"), "written_by": ("integer", "N")},
                  comments={"written_by": "customer who wrote the review"})
    parent = Table("customers", ["id", "name"], ["id"], column_types={"id": ("integer", "N"), "name": ("text", "S")})
    c = Candidate("reviews", "written_by", "customers", "id", "value_only", distinct=3, contained=3)
    return c, child, parent


def test_prompt_has_schema_but_no_values_by_default():
    c, child, parent = tables_for_prompt()
    text = prompt(c, child, parent, None)
    assert "customer who wrote the review" in text and "3 of 3" in text and "Example values" not in text
    assert "Example values of reviews.written_by: 1, 2" in prompt(c, child, parent, ["1", "2"])


class FakeClient:
    def __init__(self, response=None, error=None):
        self.calls = []
        self.response, self.error = response, error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def reply(payload, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, model="claude-opus-5-5",
                           content=[SimpleNamespace(type="text", text=json.dumps(payload) if payload else "")])


def test_claude_judge_request_and_parse():
    c, child, parent = tables_for_prompt()
    client = FakeClient(reply({"related": True, "confidence": 1.4, "reason": "named after customers"}))
    v = ClaudeJudge(client=client).judge(c, child, parent, None)
    assert (v.related, v.confidence, v.judge) == (True, 1.0, "claude:claude-opus-5-5")
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]


@pytest.mark.parametrize("response, expected", [
    (reply({"related": True, "confidence": 0.9, "reason": "x"}, stop="refusal"), "declined"),
    (reply(None, stop="max_tokens"), "no answer"),
    (SimpleNamespace(stop_reason="end_turn", model="m", content=[SimpleNamespace(type="text", text="nope")]), "unreadable"),
])
def test_claude_judge_never_accepts_on_failure(response, expected):
    c, child, parent = tables_for_prompt()
    v = ClaudeJudge(client=FakeClient(response)).judge(c, child, parent, None)
    assert not v.related and expected in v.reason


def test_claude_judge_api_errors():
    import anthropic
    import httpx2
    c, child, parent = tables_for_prompt()
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.APIConnectionError(request=req)
    v = ClaudeJudge(client=FakeClient(error=err)).judge(c, child, parent, None)
    assert not v.related and v.failed and "network" in v.reason
    auth = anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=req), body=None)
    v = ClaudeJudge(client=FakeClient(error=auth)).judge(c, child, parent, None)
    assert not v.related and v.failed and "credentials" in v.reason
    missing = TypeError("Could not resolve authentication method. Expected one of api_key, auth_token")
    v = ClaudeJudge(client=FakeClient(error=missing)).judge(c, child, parent, None)
    assert not v.related and v.failed and "credentials" in v.reason
    with pytest.raises(TypeError):  # other TypeErrors are bugs and still surface
        ClaudeJudge(client=FakeClient(error=TypeError("unexpected keyword"))).judge(c, child, parent, None)


def test_key_types_must_match_in_sql_and_in_the_graph():
    assert infer.key_compatible("integer", "bigint")
    assert infer.key_compatible("character varying(20)", "text")
    assert not infer.key_compatible("double precision", "integer")  # 1.0 and 1 are different graph keys
    assert not infer.key_compatible("time without time zone", "date")  # no equality operator
    assert not infer.key_compatible("numeric(10,2)", "numeric")
    assert not infer.key_compatible("numeric", "numeric")  # fractional values collapse as JSON floats
    assert infer.key_compatible("uuid", "uuid") and infer.key_compatible("date", "date")
    # char(n) holds text: its padding is dropped when comparing and when building graph keys
    assert infer.key_compatible("character varying(20)", "character(5)")
    assert infer.key_compatible("character(3)", "text") and infer.key_compatible("bpchar", "character(7)")
    assert not infer.key_compatible("character(3)", "integer")
    assert infer.is_padded("character(3)") and not infer.is_padded("character varying(3)")


def test_threshold_is_not_rounded():
    c = Candidate("a", "b", "c", "d", "name_rule", distinct=20001, contained=19000)
    assert c.inclusion < 0.95 and c.evidence()["inclusion"] == 0.95


def _t(name, cols, pk):
    return Table(name, list(cols), pk, column_types={c: (t, "N") for c, t in cols.items()})


def test_junction_table_keys_are_candidates():
    tables = {
        "users": _t("users", {"id": "integer"}, ["id"]),
        "roles": _t("roles", {"id": "bigint"}, ["id"]),
        "user_roles": _t("user_roles", {"user_id": "integer", "role_id": "integer"}, ["user_id", "role_id"]),
        "scores": _t("scores", {"id": "integer", "value": "double precision"}, ["id"]),
    }
    naming = Naming(column_patterns=["{table}_{key}"], aliases={"user": "users", "role": "roles"})
    got = {(c.child, c.column, c.parent, c.method) for c in infer.find_candidates(tables, naming)}
    assert ("user_roles", "user_id", "users", "name_rule") in got
    assert ("user_roles", "role_id", "roles", "name_rule") in got
    # a lone "id" key is not guessed against other keys by value, nor against itself
    assert not any(child in ("users", "roles", "scores") and col == "id" for child, col, *_ in got)
    # double precision never pairs with an integer key
    assert not any(col == "value" for _, col, *_ in got)



def test_key_only_pattern_needs_a_key_name_one_table_owns():
    tables = {
        "races": _t("races", {"raceId": "integer"}, ["raceId"]),
        "results": _t("results", {"resultId": "integer", "raceId": "integer", "id": "integer"}, ["resultId"]),
        "circuits": _t("circuits", {"id": "integer"}, ["id"]),
        "seasons": _t("seasons", {"id": "integer"}, ["id"]),
        "laps": _t("laps", {"lapId": "integer"}, ["lapId"]),
    }
    naming = Naming(column_patterns=["{key}"])
    got = {(c.child, c.column, c.parent, c.method) for c in infer.find_candidates(tables, naming, value_only=False)}
    assert got == {("results", "raceId", "races", "name_rule")}  # "id" has two owners, a lone key points nowhere
    assert infer.find_candidates(tables, value_only=False) == []  # no naming, no name candidates


def test_key_less_table_references_become_one_edge():
    tables = {
        "hero": _t("hero", {"id": "integer"}, ["id"]),
        "power": _t("power", {"id": "integer"}, ["id"]),
        "hero_power": _t("hero_power", {"hero_id": "integer", "power_id": "integer", "level": "integer"}, []),
        "log": _t("log", {"hero_id": "integer"}, []),
    }
    got = infer.find_candidates(tables, Naming(column_patterns=["{table}_{key}"]), value_only=False)
    assert {(c.child, c.column) for c in got} >= {("hero_power", "hero_id"), ("hero_power", "power_id"), ("log", "hero_id")}
    spec, warnings = introspect.draft_spec(tables, "testgraph", "public")
    assert any(w.startswith("hero_power: no primary key") for w in warnings)
    for c in got:
        c.accepted = c.method == "name_rule"
    added = infer.add_to_spec(spec, tables, got, warnings)
    assert "HERO_POWER" in added
    e = spec.labels["HERO_POWER"]
    assert (e.from_label, e.to_label, e.from_columns, e.to_columns) == ("Hero", "Power", ["hero_id"], ["power_id"])
    assert e.properties == ["level"] and e.inferred["junction"]
    assert not any(w.startswith("hero_power:") for w in warnings)
    assert any(w.startswith("log: no primary key and 1 reference") for w in warnings)


def test_key_less_table_counts_declared_and_inferred_references():
    from governed_ontology.introspect import ForeignKey
    from governed_ontology.spec import _evidence_str
    tables = {
        "hero": _t("hero", {"id": "integer"}, ["id"]),
        "power": _t("power", {"id": "integer"}, ["id"]),
        "hero_power": Table("hero_power", ["hero_id", "power_id"], [],
                            [ForeignKey("f", ["hero_id"], "hero", ["id"])],
                            column_types={"hero_id": ("integer", "N"), "power_id": ("integer", "N")}),
    }
    spec, warnings = introspect.draft_spec(tables, "testgraph", "public")
    got = infer.find_candidates(tables, Naming(column_patterns=["{table}_{key}"]), value_only=False)
    assert {(c.child, c.column) for c in got} == {("hero_power", "power_id")}  # the declared one is not guessed
    for c in got:
        c.accepted = True
    assert infer.add_to_spec(spec, tables, got, warnings) == ["HERO_POWER"]
    e = spec.labels["HERO_POWER"]
    assert (e.from_label, e.from_columns, e.to_label, e.to_columns) == ("Hero", ["hero_id"], "Power", ["power_id"])
    assert e.properties == [] and e.inferred["from"] == {"method": "declared"}
    assert _evidence_str(e.inferred).startswith("junction (from: method=declared; to: method=name_rule")

def test_declared_junction_table_is_drafted_as_an_edge():
    from governed_ontology.introspect import ForeignKey
    tables = {
        "a": Table("a", ["id"], ["id"]),
        "b": Table("b", ["id"], ["id"]),
        "a_b": Table("a_b", ["a_id", "b_id", "since"], [],
                     [ForeignKey("f1", ["a_id"], "a", ["id"]), ForeignKey("f2", ["b_id"], "b", ["id"])]),
    }
    spec, warnings = introspect.draft_spec(tables, "testgraph", "public")
    e = spec.labels["A_B"]
    assert e.is_edge and (e.from_label, e.to_label) == ("A", "B") and e.properties == ["since"]
    assert not warnings

CHAR_KEYS = """
CREATE SCHEMA codes;
CREATE TABLE codes.dept (code char(5) PRIMARY KEY, name text);
CREATE TABLE codes.staff (id int PRIMARY KEY, code varchar(10), parent_code char(7));
INSERT INTO codes.dept VALUES ('D1', 'one'), ('D22', 'two'), ('D333', 'three');
INSERT INTO codes.staff VALUES (1, 'D1', 'D22'), (2, 'D22', 'D1'), (3, 'D333', NULL), (4, 'D1', 'D333');
GRANT USAGE ON SCHEMA codes TO support;
GRANT SELECT ON ALL TABLES IN SCHEMA codes TO support;
"""


@pytest.mark.integration
def test_char_keys_match_varchar_and_char_references(database):
    """A varchar or a longer char(n) column referencing a char(n) key is found, and its edges load."""
    from governed_ontology import loader
    from governed_ontology.cli import apply_spec
    with db.connect(database) as conn:
        conn.execute(CHAR_KEYS)
        tables = introspect.read_tables(conn, "codes")
        naming = Naming(column_patterns=["{key}", "parent_{key}"])
        cands = infer.infer(conn, "codes", tables, Options(naming=naming))
        by = {(c.child, c.column, c.parent): c for c in cands}
        for col in ("code", "parent_code"):
            c = by[("staff", col, "dept")]
            assert c.accepted and c.inclusion == 1.0, c
        spec, _ = introspect.draft_spec(tables, "codegraph", "codes")
        assert sorted(infer.add_to_spec(spec, tables, cands)) == ["STAFF_CODE", "STAFF_PARENT"]
        apply_spec(conn, spec)
        stats = loader.load(conn, conn, spec)
        assert not stats.dangling_edges
        rows = db.cypher(conn, "codegraph", "MATCH (s:Staff)-[:STAFF_CODE]->(d:Dept) RETURN d.code", ["c"])
        # the padding is gone from the key and from the property
        assert sorted(json.loads(r[0]) for r in rows) == ["D1", "D1", "D22", "D333"]
        assert len(db.cypher(conn, "codegraph", "MATCH ()-[e:STAFF_PARENT]->() RETURN e", ["e"])) == 3


@pytest.mark.integration
def test_char_key_comparison_follows_the_graph_keys(database):
    """A varchar value with a trailing space would not find its char(n) key in the graph, so it does not count."""
    with db.connect(database) as conn:
        conn.execute(CHAR_KEYS)
        conn.execute("CREATE TABLE codes.notes (id int PRIMARY KEY, code varchar(10), dept char(9));"
                     "INSERT INTO codes.notes VALUES (1, 'D1', 'D22'), (2, 'D1 ', 'D333'), (3, 'D22', 'D333')")
        tables = introspect.read_tables(conn, "codes")
        c = Candidate("notes", "code", "dept", "code", "name_rule")
        infer.measure(conn, "codes", c, 100, tables)
        assert (c.distinct, c.contained) == (3, 2)
        c = Candidate("staff", "parent_code", "dept", "code", "name_rule")  # char(7) -> char(5)
        infer.measure(conn, "codes", c, 100, tables)
        assert (c.distinct, c.contained) == (3, 3)
        c = Candidate("notes", "dept", "staff", "code", "name_rule")  # char(9) -> a varchar column
        infer.measure(conn, "codes", c, 100, tables)
        assert (c.distinct, c.contained) == (2, 2)


BLANKS = """
CREATE SCHEMA blanks;
CREATE TABLE blanks.dept (code varchar(5) PRIMARY KEY);
CREATE TABLE blanks.staff (id int PRIMARY KEY, code varchar(5), pad char(4));
CREATE TABLE blanks.eip (id int PRIMARY KEY, code varchar(5));
INSERT INTO blanks.dept VALUES (''), ('D1'), ('D2');
INSERT INTO blanks.staff VALUES (1, '', '    '), (2, '  ', NULL), (3, E'\\t\\n', NULL), (4, 'D1', 'D1'), (5, NULL, 'D9');
INSERT INTO blanks.eip VALUES (1, ''), (2, ''), (3, ' ');
"""


@pytest.mark.integration
def test_blank_strings_are_not_values(database):
    """'' and whitespace-only strings count as no value, like NULL, so a shared '' links nothing."""
    with db.connect(database) as conn:
        conn.execute(BLANKS)
        tables = introspect.read_tables(conn, "blanks")
        c = Candidate("staff", "code", "dept", "code", "name_rule")
        infer.measure(conn, "blanks", c, 100, tables)
        assert (c.distinct, c.contained) == (1, 1)
        c = Candidate("staff", "pad", "dept", "code", "name_rule")  # char(4) of spaces is blank too
        infer.measure(conn, "blanks", c, 100, tables)
        assert (c.distinct, c.contained) == (2, 1)
        cands = infer.infer(conn, "blanks", tables, Options(naming=Naming(column_patterns=["{key}"])))
    eip = next(x for x in cands if x.child == "eip")
    assert (eip.distinct, eip.accepted, eip.reason) == (0, False, "no values")


NO_KEYS = """
CREATE SCHEMA nokeys;
CREATE TABLE nokeys.declared (id int PRIMARY KEY, other int);
CREATE TABLE nokeys.item (name text, id varchar(10), code varchar(5), note text, qty int, price numeric(8,2),
                          made date, long_text text);
CREATE TABLE nokeys.one (label text, n int);
CREATE TABLE nokeys.empty (id int);
CREATE TABLE nokeys.link (a int REFERENCES nokeys.declared (id), b int);
CREATE TABLE nokeys.dup (id int, item_id varchar(10));
INSERT INTO nokeys.declared VALUES (1, 1), (2, 1);
INSERT INTO nokeys.item VALUES ('big box', 'i1', 'A', 'x', 1, 1.5, '2026-01-01', repeat('a', 200)),
                               ('cup', 'i2', '', 'y', 2, 2.5, '2026-01-02', repeat('b', 200)),
                               ('mug', 'i3', 'C', NULL, 3, 3.5, '2026-01-03', repeat('c', 200));
INSERT INTO nokeys.one VALUES ('only', 1);
INSERT INTO nokeys.link VALUES (1, 1), (2, 2);
INSERT INTO nokeys.dup VALUES (1, 'i1'), (1, 'i2'), (2, 'i3'), (3, 'i3');
"""


@pytest.mark.integration
def test_keys_from_data(database):
    """A table without any declared key gets one from its rows; declared keys and link tables are left alone."""
    with db.connect(database) as conn:
        conn.execute(NO_KEYS)
        tables = introspect.read_tables(conn, "nokeys")
        notes = introspect.keys_from_data(conn, tables, "nokeys")
        item, one = tables["item"], tables["one"]
        # id first by its name; name has spaces but is still unique; code has '', note a NULL, price is numeric,
        # made is a date and long_text is too long to be an identifier
        assert item.primary_key == ["id"] and item.unique_keys == [["name"], ["qty"]]
        assert item.data_key_columns == {"id", "name", "qty"}
        assert item.key_evidence["method"] == "data_key" and item.key_evidence["values_checked"] == 3
        assert one.primary_key == ["label"] and one.unique_keys == []  # one row: every column is distinct
        for name in ("empty", "link", "dup"):
            assert tables[name].primary_key == [] and not tables[name].key_evidence, name
        assert tables["declared"].primary_key == ["id"] and not tables["declared"].key_evidence
        assert any(n.startswith("item: no declared key; key id found in the data (3 rows") for n in notes)
        spec, _ = introspect.draft_spec(tables, "nokeysgraph", "nokeys")
        assert spec.labels["Item"].inferred["method"] == "data_key" and spec.labels["Declared"].inferred is None
        # a relation to a key from the data says so in its evidence
        cands = infer.infer(conn, "nokeys", tables, Options(naming=Naming(column_patterns=["{table}_id"])))
    c = next(x for x in cands if (x.child, x.column, x.parent) == ("dup", "item_id", "item"))
    assert c.accepted and c.evidence()["target_key"] == "from data, not declared"


def test_unique_key_from_data_is_no_owner_of_a_key_name():
    """A side table with one row per owner has a distinct copy of the owner's id; `{key}` must not point at it."""
    def t(name, cols, pk, uniques=(), data=()):
        return Table(name, list(cols), list(pk), unique_keys=[[u] for u in uniques],
                     column_types={c: ("character varying(5)", "S") for c in cols}, data_key_columns=set(data))
    tables = {"owner": t("owner", ["owner_id", "name"], ["owner_id"]),
              "side": t("side", ["id", "owner_id"], ["id"], ["owner_id"], ["id", "owner_id"]),
              "thing": t("thing", ["id", "owner_id"], ["id"])}
    got = {(c.child, c.column, c.parent) for c in infer.find_candidates(tables, Naming(column_patterns=["{key}"]),
                                                                       value_only=False)}
    # owner_id is owned by owner alone: the side table's copy, unique only in the data, does not count
    assert got == {("thing", "owner_id", "owner"), ("side", "owner_id", "owner")}
    # a pattern that names the table may still point at a unique key from the data
    got = {(c.child, c.column, c.parent) for c in infer.find_candidates(
        tables, Naming(column_patterns=["{table}_{key}"]), value_only=False)}
    assert ("thing", "owner_id", "side") not in got
    tables["thing"].columns.append("side_owner_id")
    tables["thing"].column_types["side_owner_id"] = ("character varying(5)", "S")
    got = {(c.child, c.column, c.parent, c.parent_key) for c in infer.find_candidates(
        tables, Naming(column_patterns=["{table}_{key}"]), value_only=False)}
    assert ("thing", "side_owner_id", "side", "owner_id") in got


SELF_REFS = """
CREATE SCHEMA selfref;
CREATE TABLE selfref.node (id varchar(5) PRIMARY KEY, node_id varchar(5), parent_id varchar(5));
INSERT INTO selfref.node VALUES ('a', 'a', NULL), ('b', 'b', 'a'), ('c', 'c', 'a'), ('d', 'a', 'b'), ('e', '', 'e');
"""


@pytest.mark.integration
def test_self_reference_that_copies_its_own_key_is_rejected(database):
    """node_id equals its own row's id in 3 of 4 rows: a second id. parent_id points at other rows (one root at itself)."""
    with db.connect(database) as conn:
        conn.execute(SELF_REFS)
        tables = introspect.read_tables(conn, "selfref")
        assert infer.same_row_share(conn, "selfref", tables, "node", "node_id", "id") == 0.75  # '' is not a value
        cands = infer.infer(conn, "selfref", tables, Options(naming=Naming(column_patterns=["{table}_id",
                                                                                            "parent_{key}"])))
    by = {c.column: c for c in cands}
    assert by["node_id"].inclusion == 1.0 and not by["node_id"].accepted
    assert by["node_id"].reason == "equals its own row's id in 75% of rows: a copy of the key, not a reference"
    assert by["parent_id"].accepted


@pytest.mark.integration
def test_failed_comparison_skips_only_that_candidate(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        bad = Candidate("reviews", "no_such_column", "products", "id", "name_rule")
        orig = infer.find_candidates
        infer.find_candidates = lambda t, *a, **k: [bad] + orig(t, *a, **k)
        try:
            cands = infer.infer(conn, "shop", tables, Options(naming=SHOP_NAMING))
        finally:
            infer.find_candidates = orig
    assert not bad.accepted and "could not compare" in bad.reason
    assert any(c.column == "product_id" and c.accepted for c in cands)


@pytest.mark.integration
def test_only_readable_columns_are_drafted(database):
    with db.connect(database) as conn:
        conn.execute("CREATE ROLE col_reader LOGIN PASSWORD 'x'")
        conn.execute("GRANT USAGE ON SCHEMA shop TO col_reader")
        conn.execute("GRANT SELECT (id, order_id) ON shop.payments TO col_reader")
        conn.commit()
        with conn.transaction():
            conn.execute("SET LOCAL ROLE col_reader")
            tables = introspect.read_tables(conn, "shop")
    assert tables["payments"].columns == ["id", "order_id"]
    assert tables["customers"].columns == []


def test_diff_shows_a_changed_target():
    from governed_ontology.spec import Label

    def spec(to):
        s = Spec(graph="g1", version=1)
        s.labels["E"] = Label(name="E", kind="edge", table="a", from_label="A", to_label=to,
                              from_columns=["id"], to_columns=["x"], inferred={"method": "name_rule"})
        return s
    changes = [str(c) for c in diff(spec("B"), spec("C"))]
    assert any("endpoints" in c and "-> C" in c and "[INFERRED]" in c for c in changes)


def test_claude_namer_request_and_parse():
    tables = {"tb_customer": _t("tb_customer", {"no": "integer"}, ["no"]),
              "tb_order": _t("tb_order", {"no": "integer", "cust_no": "integer"}, ["no"])}
    client = FakeClient(reply({"table_prefixes": ["tb_"], "column_patterns": ["{table}_{key}"],
                               "aliases": [{"alias": "cust", "table": "tb_customer"}]}))
    n = ClaudeNamer(client=client).read(tables)
    assert (n.table_prefixes, n.column_patterns, n.aliases) == (["tb_"], ["{table}_{key}"], {"cust": "tb_customer"})
    assert n.by == "llm:claude-opus-5-5"
    call = client.calls[0]
    assert call["output_config"]["format"]["type"] == "json_schema" and "tb_order" in call["messages"][0]["content"]
    got = infer.find_candidates(tables, n.cleaned(tables)[0], value_only=False)
    assert [(c.child, c.column, c.parent, c.pattern) for c in got] == [("tb_order", "cust_no", "tb_customer", "{table}_{key}")]


@pytest.mark.parametrize("response", [
    reply({"x": 1}, stop="refusal"),
    reply(None, stop="max_tokens"),
    SimpleNamespace(stop_reason="end_turn", model="m", content=[SimpleNamespace(type="text", text="nope")]),
    reply({"table_prefixes": [], "column_patterns": []}),  # aliases missing
])
def test_claude_namer_raises_on_failure(response):
    with pytest.raises(RuntimeError):
        ClaudeNamer(client=FakeClient(response)).read({"a": _t("a", {"id": "integer"}, ["id"])})


def test_naming_prompt_samples_a_large_catalog():
    tables = {f"t{i:04}": _t(f"t{i:04}", {"id": "integer"}, ["id"]) for i in range(1000)}
    text = naming_prompt(tables, max_tables=50)
    assert "50 of 1000 tables" in text and "t0999" in text  # every name is still listed
    assert text.count("\n- t") == 50


def test_spec_keeps_naming_and_diff_reports_it():
    base = Spec(graph="graph1", version=1)
    assert "naming" not in base.to_dict()  # specs written before naming keep their digest
    named = Spec.from_yaml(base.to_yaml())
    named.naming = Naming(column_patterns=["{table}_{key}"], by="file").to_dict()
    again = Spec.from_yaml(named.to_yaml())
    assert again.naming == named.naming and again.digest() != base.digest()
    changes = diff(base, again)
    assert [(c.label, c.widens_access) for c in changes] == [("(naming)", False)]
    assert "patterns=['{table}_{key}']" in str(changes[0])
    bad = base.to_dict() | {"naming": {"rules": []}}
    with pytest.raises(Exception, match="naming"):
        Spec.from_dict(bad)


def test_spec_copies_naming():
    old = Spec(graph="graph1", version=1, naming={"column_patterns": ["{table}_{key}"], "aliases": {"a": "t"}})
    new = Spec.from_dict(old.to_dict())
    new.naming["aliases"]["b"] = "t"
    assert old.naming["aliases"] == {"a": "t"} and [c.label for c in diff(old, new)] == ["(naming)"]


def _fake_claude(tmp_path, monkeypatch, reply: dict, exit_code: int = 0):
    """A `claude` on PATH that records its arguments and stdin and prints reply as JSON."""
    import stat
    script = tmp_path / "claude"
    record = f"open({str(tmp_path / 'args.json')!r}, 'w', encoding='utf-8')"
    script.write_text("#!/usr/bin/env python3\nimport json, sys\n"
                      f"{record}.write(json.dumps({{'argv': sys.argv[1:], 'stdin': sys.stdin.read()}}))\n"
                      f"print({json.dumps(json.dumps(reply))})\nsys.exit({exit_code})\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tmp_path}:{__import__('os').environ['PATH']}")
    return tmp_path / "args.json"


def test_claude_code_backend_judges_through_the_cli(tmp_path, monkeypatch):
    from governed_ontology.judge import ClaudeJudge, make_client
    args = _fake_claude(tmp_path, monkeypatch, {"subtype": "success", "is_error": False, "result": "",
                                                "structured_output": {"related": True, "confidence": 1.4, "reason": "r"},
                                                "modelUsage": {"claude-opus-5-5": {}}})
    child = Table("reviews", ["id", "written_by"], ["id"], [], [])
    parent = Table("customers", ["id"], ["id"], [], [])
    c = Candidate("reviews", "written_by", "customers", "id", "value_only", distinct=3, contained=3)
    v = ClaudeJudge(client=make_client("claude-code")).judge(c, child, parent, None)
    assert (v.related, v.confidence, v.judge, v.failed) == (True, 1.0, "claude:claude-opus-5-5", False)
    sent = json.loads(args.read_text(encoding="utf-8"))
    assert "written_by" in sent["stdin"]  # the prompt goes on stdin, not the command line
    argv = sent["argv"]
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv
    assert json.loads(argv[argv.index("--json-schema") + 1])["required"] == ["related", "confidence", "reason"]


def test_claude_code_backend_failures_are_reported_not_raised(tmp_path, monkeypatch):
    from governed_ontology.judge import ClaudeJudge, ClaudeNamer, make_client
    _fake_claude(tmp_path, monkeypatch, {"subtype": "success", "is_error": True, "result": "Not logged in"}, 1)
    c = Candidate("reviews", "written_by", "customers", "id", "value_only")
    t = Table("reviews", ["id", "written_by"], ["id"], [], [])
    v = ClaudeJudge(client=make_client("claude-code")).judge(c, t, t, None)
    assert v.failed and "Not logged in" in v.reason
    with pytest.raises(RuntimeError, match="Not logged in"):
        ClaudeNamer(client=make_client("claude-code")).read({"reviews": t})


def test_claude_code_backend_needs_the_cli(monkeypatch):
    from governed_ontology.judge import make_client
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(RuntimeError, match="not found on PATH"):
        make_client("claude-code")
