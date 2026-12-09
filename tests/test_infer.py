import json
from types import SimpleNamespace

import pytest

from governed_ontology import db, infer, introspect
from governed_ontology.infer import Candidate, Options, Verdict, name_matches, singular
from governed_ontology.introspect import Table
from governed_ontology.judge import ClaudeJudge, prompt
from governed_ontology.spec import Spec, diff


class FakeJudge:
    """Says yes to written_by -> customers only."""

    def __init__(self):
        self.seen = []

    def judge(self, c, child, parent, samples):
        self.seen.append((c.child, c.column, c.parent, samples))
        ok = (c.column, c.parent) == ("written_by", "customers")
        return Verdict(ok, 0.9 if ok else 0.2, "names agree" if ok else "coincidence", "fake")


def test_name_rules():
    assert singular("categories") == "category" and singular("boxes") == "box" and singular("class") == "class"
    for col in ("product_id", "productid", "product", "products_id", "product_ref", "product_no"):
        assert name_matches(col, "products", "id"), col
    assert not name_matches("written_by", "products", "id")


@pytest.mark.integration
def test_infer_on_shop(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        judge = FakeJudge()
        cands = infer.infer(conn, "shop", tables, Options(judge=judge))
        spec, _ = introspect.draft_spec(tables, "shopgraph", "shop")
        added = infer.add_to_spec(spec, tables, cands)

    by = {(c.child, c.column, c.parent): c for c in cands}
    product = by[("reviews", "product_id", "products")]
    assert product.method == "name_rule" and product.accepted and product.inclusion == 1.0
    ref = by[("reviews", "written_by", "customers")]
    assert ref.method == "value_only" and ref.accepted and ref.verdict.judge == "fake"
    # the same values also fit reviews.id; the judge rejects that
    self_ref = by[("reviews", "written_by", "reviews")]
    # the model's own words stay in the evidence, not in the logged reason
    assert not self_ref.accepted and self_ref.reason == "judge: not related (confidence 0.20)"
    # declared foreign keys are not candidates; quantity has too few values for a name-less guess
    assert ("orders", "customer_id", "customers") not in by
    assert not by[("orders", "quantity", "customers")].accepted
    assert all(samples is None for *_, samples in judge.seen)  # no data sent by default

    assert sorted(added) == ["REVIEWS_PRODUCT", "REVIEWS_WRITTEN_BY"]
    edge = spec.labels["REVIEWS_PRODUCT"]
    assert (edge.from_label, edge.to_label, edge.from_columns, edge.to_columns) == ("Reviews", "Products", ["id"], ["product_id"])
    assert edge.inferred == {"method": "name_rule", "inclusion": 1.0, "values_checked": 2}
    assert spec.labels["REVIEWS_WRITTEN_BY"].inferred["confidence"] == 0.9

    again = Spec.from_yaml(spec.to_yaml())
    assert again.labels["REVIEWS_PRODUCT"].inferred == edge.inferred
    base, _ = introspect.draft_spec(tables, "shopgraph", "shop")
    flagged = [str(c) for c in diff(base, again)]
    assert len(flagged) == 2 and all("[INFERRED]" in f for f in flagged)


@pytest.mark.integration
def test_without_judge_value_only_is_left_out(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        cands = infer.infer(conn, "shop", tables, Options())
    ref = next(c for c in cands if (c.column, c.parent) == ("written_by", "customers"))
    assert not ref.accepted and "needs a judge" in ref.reason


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
        infer.add_to_spec(spec, tables, infer.infer(conn, "shop", tables, Options(judge=FakeJudge())))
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


def test_name_rule_ignores_key_case_and_threshold_is_not_rounded():
    assert name_matches("product_id", "products", "ID")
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
    got = {(c.child, c.column, c.parent, c.method) for c in infer.find_candidates(tables)}
    assert ("user_roles", "user_id", "users", "name_rule") in got
    assert ("user_roles", "role_id", "roles", "name_rule") in got
    # a lone "id" key is not guessed against other keys by value, nor against itself
    assert not any(child in ("users", "roles", "scores") and col == "id" for child, col, *_ in got)
    # double precision never pairs with an integer key
    assert not any(col == "value" for _, col, *_ in got)



def test_same_name_as_a_specific_parent_key():
    tables = {
        "races": _t("races", {"raceId": "integer"}, ["raceId"]),
        "results": _t("results", {"resultId": "integer", "raceId": "integer", "id": "integer"}, ["resultId"]),
        "circuits": _t("circuits", {"id": "integer"}, ["id"]),
        "laps": _t("laps", {"raceId": "integer"}, ["raceId"]),  # its own lone key: not pointed at races by name
    }
    got = {(c.child, c.column, c.parent, c.method) for c in infer.find_candidates(tables, value_only=False)}
    assert ("results", "raceId", "races", "name_rule") in got
    assert not any(col == "id" and parent == "circuits" for _, col, parent, _ in got)  # generic key
    assert not any(child == "laps" for child, *_ in got)


def test_key_less_table_references_become_one_edge():
    tables = {
        "hero": _t("hero", {"id": "integer"}, ["id"]),
        "power": _t("power", {"id": "integer"}, ["id"]),
        "hero_power": _t("hero_power", {"hero_id": "integer", "power_id": "integer", "level": "integer"}, []),
        "log": _t("log", {"hero_id": "integer"}, []),
    }
    got = infer.find_candidates(tables, value_only=False)
    assert {(c.child, c.column) for c in got} >= {("hero_power", "hero_id"), ("hero_power", "power_id"), ("log", "hero_id")}
    spec, warnings = introspect.draft_spec(tables, "testgraph", "public")
    assert any(w.startswith("hero_power: no primary key") for w in warnings)
    for c in got:
        c.accepted = c.method == "name_rule"
    added = infer.add_to_spec(spec, tables, got, warnings)
    assert "HEROPOWER" in added
    e = spec.labels["HEROPOWER"]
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
    got = infer.find_candidates(tables, value_only=False)
    assert {(c.child, c.column) for c in got} == {("hero_power", "power_id")}  # the declared one is not guessed
    for c in got:
        c.accepted = True
    assert infer.add_to_spec(spec, tables, got, warnings) == ["HEROPOWER"]
    e = spec.labels["HEROPOWER"]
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
    e = spec.labels["AB"]
    assert e.is_edge and (e.from_label, e.to_label) == ("A", "B") and e.properties == ["since"]
    assert not warnings

@pytest.mark.integration
def test_failed_comparison_skips_only_that_candidate(database):
    with db.connect(database) as conn:
        tables = introspect.read_tables(conn, "shop")
        bad = Candidate("reviews", "no_such_column", "products", "id", "name_rule")
        orig = infer.find_candidates
        infer.find_candidates = lambda t, **k: [bad] + orig(t, **k)
        try:
            cands = infer.infer(conn, "shop", tables, Options())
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
