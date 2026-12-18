"""init --llm-describe: comments first, then the LLM fills only empty slots; terms never widen access."""

import json
from types import SimpleNamespace

import pytest

from governed_ontology.describe import ClaudeDescriber, fill_meaning
from governed_ontology.introspect import Table
from governed_ontology.spec import Meaning, Spec


def _spec(n_tables=2, **extra):
    labels = {}
    for i in range(n_tables):
        labels[f"T{i}"] = {"source": {"table": f"t{i}", "key": ["id"]}, "properties": ["id", "name"],
                           "readers": ["r"]}
    labels["T0_T1"] = {"kind": "edge", "readers": ["r"], "properties": [],
                       "source": {"table": "t0", "from": "T0", "to": "T1", "from_columns": ["id"],
                                  "to_columns": ["t1_id"]}}
    return Spec.from_dict({"graph": "ggg", "version": 1, "labels": labels, **extra})


def _tables(n=2, comments=None):
    out = {f"t{i}": Table(f"t{i}", ["id", "name", "t1_id"], ["id"], readers=["r"]) for i in range(n)}
    for (t, c), text in (comments or {}).items():
        out[t].comments[c] = text
    return out


class FakeDescriber:
    """Answers every label on the tables it is shown; records what it was shown."""

    name = "llm:fake"

    def __init__(self, terms=(), extra_labels=None):
        self.label_calls, self.term_calls = [], []
        self._terms, self._extra = list(terms), extra_labels or {}

    def labels(self, prompt_tables, spec, samples):
        self.label_calls.append(([t.name for t in prompt_tables], samples))
        shown = {t.name for t in prompt_tables}
        out = {l.name: {"description": f"about {l.name}", "synonyms": [f"{l.name.lower()}s"],
                        "properties": {p: f"{l.name}.{p}" for p in l.properties}}
               for l in spec.labels.values() if l.table in shown}
        out.update(self._extra)
        return out

    def terms(self, spec, existing, labels=None):
        self.term_calls.append((list(existing), labels))
        return list(self._terms)


def test_comments_fill_properties_before_the_llm():
    spec = _spec()
    fill_meaning(spec, _tables(comments={("t0", "name"): "legal name"}), FakeDescriber())
    m = spec.labels["T0"].meaning
    assert m.properties == {"id": "T0.id", "name": "legal name"} and m.by == "comment+llm:fake"
    assert spec.labels["T1"].meaning.by == "llm:fake"


def test_only_empty_slots_are_filled():
    spec = _spec()
    spec.labels["T0"].meaning = Meaning(description="reviewed text", properties={"id": "reviewed key"}, by="human")
    fill_meaning(spec, _tables(), FakeDescriber())
    m = spec.labels["T0"].meaning
    assert m.description == "reviewed text" and m.properties["id"] == "reviewed key"
    assert m.synonyms == ["t0s"] and m.properties["name"] == "T0.name" and m.by == "human+llm:fake"


def test_batches_hold_at_most_30_tables_and_edges_ride_with_their_table():
    spec, d = _spec(65), FakeDescriber()
    fill_meaning(spec, _tables(65), d)
    assert [len(names) for names, _ in d.label_calls] == [30, 30, 5]
    assert spec.labels["T0_T1"].meaning.description == "about T0_T1"


def test_a_fully_described_spec_makes_no_label_call():
    spec, d = _spec(), FakeDescriber()
    fill_meaning(spec, _tables(), d)
    d2 = FakeDescriber()
    fill_meaning(spec, _tables(), d2)
    assert d2.label_calls == [] and len(d2.term_calls) == 1


def test_unknown_labels_and_properties_are_dropped_with_a_note():
    spec = _spec()
    d = FakeDescriber(extra_labels={"Ghost": {"description": "x"},
                                    "T1": {"description": "t1", "properties": {"nope": "x", "id": "key"}}})
    notes = fill_meaning(spec, _tables(), d)
    assert "Ghost" not in spec.labels and spec.labels["T1"].meaning.properties == {"id": "key"}
    assert any("Ghost" in n for n in notes) and any("nope" in n for n in notes)


def test_terms_get_mentioned_labels_added_and_duplicates_dropped():
    spec = _spec(terms={"old": {"name": "Old", "definition": "on T0", "labels": ["T0"]}})
    d = FakeDescriber(terms=[
        {"key": "pairs", "name": "Pairs", "definition": "T0 rows linked to T1", "labels": ["T0"]},
        {"key": "old", "name": "Again", "definition": "x", "labels": ["T0"]},
        {"key": "other", "name": "Old", "definition": "x", "labels": ["T0"]},
        {"key": "ghost", "name": "Ghost", "definition": "x", "labels": ["Nope"]},
        {"key": "bad key", "name": "Bad", "definition": "x", "labels": ["T0"]},
    ])
    notes = fill_meaning(spec, _tables(), d)
    assert set(spec.terms) == {"old", "pairs"}
    assert spec.terms["pairs"].labels == ["T0", "T1"] and spec.terms["pairs"].by == "llm:fake"
    assert spec.terms["old"].definition == "on T0"
    assert d.term_calls[0][0] == ["old (Old)"]
    assert sum("term" in n for n in notes) >= 4


def test_terms_are_asked_per_connected_group_when_the_spec_is_large(monkeypatch):
    import governed_ontology.describe as describe
    monkeypatch.setattr(describe, "TERMS_MAX_LABELS", 2)
    spec, d = _spec(4), FakeDescriber()
    fill_meaning(spec, _tables(4), d)
    groups = sorted(sorted(g) for _, g in d.term_calls)
    assert groups == [["T0", "T0_T1", "T1"], ["T2", "T3"]]


def test_samples_are_sent_only_when_asked(monkeypatch):
    import governed_ontology.describe as describe
    monkeypatch.setattr(describe, "column_samples", lambda conn, schema, table, col, n=5: [f"{table}-{col}"])
    d = FakeDescriber()
    fill_meaning(_spec(), _tables(), d, conn=object(), schema="s")
    assert d.label_calls[0][1] is None
    d = FakeDescriber()
    fill_meaning(_spec(), _tables(), d, conn=object(), schema="s", send_samples=True)
    assert d.label_calls[0][1]["t0"]["name"] == ["t0-name"]


def test_a_failed_call_raises_and_writes_nothing():
    class Failing(FakeDescriber):
        def terms(self, spec, existing, labels=None):
            raise RuntimeError("API error: RateLimitError")

    spec = _spec()
    before = spec.to_dict()
    with pytest.raises(RuntimeError, match="RateLimit"):
        fill_meaning(spec, _tables(comments={("t0", "name"): "legal name"}), Failing())
    assert spec.to_dict() == before


class Scripted:
    def __init__(self, *payloads):
        self.calls, self.payloads = [], list(payloads)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(stop_reason="end_turn", model="claude-x",
                               content=[SimpleNamespace(type="text", text=json.dumps(self.payloads.pop(0)))])


def test_claude_describer_request_and_parse():
    client = Scripted(
        {"labels": [{"label": "T0", "description": "a t0", "synonyms": ["zero"],
                     "properties": [{"property": "name", "description": "its name"}]}]},
        {"terms": [{"key": "n", "name": "N", "definition": "count of T0", "expr": "", "labels": ["T0"],
                    "synonyms": []}]})
    d = ClaudeDescriber(model="claude-opus-5-5", client=client)
    spec = _spec()
    got = d.labels([_tables()["t0"]], spec, None)
    assert got == {"T0": {"description": "a t0", "synonyms": ["zero"], "properties": {"name": "its name"}}}
    prompt = client.calls[0]["messages"][0]["content"]
    assert "T0" in prompt and "T0_T1" in prompt and "Example values" not in prompt
    assert d.name == "llm:claude-x"
    assert d.terms(spec, ["old (Old)"]) == [{"key": "n", "name": "N", "definition": "count of T0", "expr": None,
                                            "labels": ["T0"], "synonyms": []}]
    assert "old (Old)" in client.calls[1]["messages"][0]["content"]


def test_claude_describer_errors_raise():
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
        create=lambda **k: SimpleNamespace(stop_reason="max_tokens", model="m", content=[]))))
    with pytest.raises(RuntimeError, match="max_tokens"):
        ClaudeDescriber(client=client).terms(_spec(), [])


def test_drafted_meaning_naming_another_label_is_dropped():
    spec = _spec()
    d = FakeDescriber(extra_labels={"T0": {"description": "rows that point at T1", "synonyms": ["zero"],
                                           "properties": {"name": "see t1"}}})
    notes = fill_meaning(spec, _tables(comments={("t1", "name"): "copied from T0"}), d)
    m0, m1 = spec.labels["T0"].meaning, spec.labels["T1"].meaning
    assert m0.description is None and "name" not in m0.properties and m0.synonyms == ["zero"]
    assert m1.properties["name"] == "T1.name"   # the comment named T0, so the LLM filled the slot
    assert sum("names other labels" in n for n in notes) == 3


def test_a_synonyms_string_is_one_synonym_not_its_letters():
    s = _spec()
    fill_meaning(s, _tables(), FakeDescriber(extra_labels={"T0": {"description": "d", "synonyms": "buyers"}}))
    assert s.labels["T0"].meaning.synonyms == ["buyers"]


def test_labels_prompt_lists_the_words_each_label_must_avoid():
    from governed_ontology.describe import labels_prompt
    s = _spec(3)
    text = labels_prompt([_tables(3)["t0"]], s, None)
    line = next(x for x in text.splitlines() if x.startswith("- T0 ("))
    assert "avoid: T0_T1, T1, T2, t1, t2" in line  # other labels and their tables, never its own
    edge = next(x for x in text.splitlines() if x.startswith("- T0_T1 ("))
    assert "avoid: T2, t2" in edge  # an edge may name its two ends


def test_terms_prompt_asks_for_cypher_or_sql_by_store():
    from governed_ontology.describe import terms_prompt
    assert "openCypher" in terms_prompt(_spec(), [], None)
    s = _spec(store="postgres")
    assert "SQL" in terms_prompt(s, [], None) and "openCypher" not in terms_prompt(s, [], None)
