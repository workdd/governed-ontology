# Meaning Layer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Specs carry descriptions, synonyms and business terms; `init --llm-describe` drafts them; the database hands each role only the meaning of labels it can read.

**Architecture:** `Meaning` hangs off `Label` and `Term` off `Spec`, both left out of `to_dict` when empty. Label meaning flows through the existing `label_shapes_for` SQL function unchanged; a new `terms_for` SQL function filters terms by SELECT on every label a term names. A new `describe.py` holds the LLM describer and the spec-filling logic.

**Tech Stack:** Python 3.11, psycopg 3, PostgreSQL 16/17 (AGE and plain), anthropic SDK or `claude` CLI through `judge.make_client`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-meaning-layer-design.md`

## Global Constraints

- A spec with no meaning and no terms keeps its digest: `meaning` and `terms` are omitted from `to_dict` when empty.
- Length caps: description 1,000 chars, `expr` 2,000 chars, at most 20 synonyms per label or term.
- `expr` is never executed and never syntax-checked.
- Term text (`name`, `definition`, `expr`, `synonyms`) naming a label outside its `labels`, by label name or a vertex label's source table, is rejected by `Spec.validate`. Match is case-insensitive; a match needs no `[A-Za-z0-9_]` character on either side.
- LLM describe batches: at most 30 tables per call. Term call: one call, or one per FK-connected group when labels exceed `judge.NAMING_MAX_TABLES` (300).
- Example values go to the LLM only with `--llm-samples`.
- Re-draft fills only empty slots (`description`, `synonyms`, each property description); non-empty slots are never overwritten, whatever `by` says.
- Integration tests need Docker (an AGE image and `postgres:17-alpine`); run them where Docker is available.
- Coverage stays at or above 80%. `uvx ruff check src tests` passes.
- Commit author is the repository's usual author.

## Review Focus

1. A label renamed with `renamed_from` while a term still lists the old name: validate fails naming the term and the unknown label (Task 1 test).
2. A label removed from the spec while a term lists it: `carry_over` drops the term into `res.dropped` instead of failing validation (Task 3 test).
3. LLM output describing a property the label does not have, or a label not in the spec: dropped with a stderr note, spec still valid (Task 5 test).
4. A role whose grant on one of a term's labels is revoked: the term disappears from `terms` for that role on the next call (Task 4 test).
5. Edges share their table with a vertex (`orders` backs `Order` and the edge `PLACED`): mentioning `orders` in a term requires only the vertex label, not the edges (Task 1 test).

---

### Task 1: Meaning and Term in the spec

**Files:**
- Modify: `src/governed_ontology/spec.py` (Label, Spec, `_label_from_dict`, `from_dict`, `to_dict`, `validate`)
- Test: `tests/test_unit.py`

**Interfaces:**
- Produces:
  - `@dataclass class Meaning: description: str | None = None; synonyms: list[str] = []; properties: dict[str, str] = {}; by: str | None = None` with `to_dict() -> dict` (non-empty keys only), `is_empty() -> bool` (true when description, synonyms and properties are all empty), `@classmethod from_dict(cls, where: str, d: dict) -> Meaning` raising `SpecError`.
  - `Label.meaning: Meaning | None = None`; serialized as `meaning` after `inferred`, omitted when `None` or empty.
  - `@dataclass class Term: key: str; name: str; definition: str; labels: list[str]; expr: str | None = None; synonyms: list[str] = []; by: str | None = None` with `to_dict()`, `from_dict(key, d)`, `text() -> str` (name, definition, expr, synonyms joined by newlines).
  - `Spec.terms: dict[str, Term]`; serialized as top-level `terms` after `labels`, omitted when empty.
  - `mentioned_labels(text: str, spec: Spec) -> set[str]`: label names whose name, or (vertex labels only) source table, appears in `text` under the Global Constraints match rule.

- [ ] **Step 1: Write failing tests in `tests/test_unit.py`**

```python
def test_meaning_and_terms_round_trip_and_old_digest_kept():
    plain = Spec.from_dict(BASE)                        # fixture dict at the top of this file
    with_m = copy.deepcopy(BASE)
    with_m["labels"]["Customer"]["meaning"] = {"description": "a buyer", "synonyms": ["client"],
                                              "properties": {"name": "full name"}, "by": "llm:x"}
    with_m["terms"] = {"revenue": {"name": "Revenue", "definition": "sum over Order", "labels": ["Order"]}}
    s = Spec.from_dict(with_m)
    assert Spec.from_yaml(s.to_yaml()).to_dict() == s.to_dict()
    assert s.labels["Customer"].meaning.properties == {"name": "full name"}
    assert Spec.from_dict(plain.to_dict()).digest() == plain.digest()
    with_m["labels"]["Customer"]["meaning"] = {"by": "llm:x"}
    del with_m["terms"]
    assert Spec.from_dict(with_m).digest() == plain.digest()   # empty meaning left out

@pytest.mark.parametrize("bad, msg", [
    ({"properties": {"nope": "x"}}, "not a property"),
    ({"description": "x" * 1001}, "1000"),
    ({"synonyms": ["s"] * 21}, "20"),
])
def test_meaning_is_checked(bad, msg): ...   # SpecError matching msg

def test_term_must_name_known_labels_and_every_label_it_mentions():
    # labels: [] -> "at least one label"; labels: ["Ghost"] -> "unknown label Ghost"
    # definition "orders of each customer" with labels ["Order"] -> SpecError "mentions ['Customer']" (table customers)
    # "Order의 합계" with labels ["Order"] -> ok;  "OrderArchive" does not match Order
    # definition naming the table "orders" -> needs Order only, not the edge PLACED that also reads orders
    # a label renamed_from Old, term labels ["Old"] -> "unknown label Old"
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_unit.py -k "meaning or term"` locally (no DB). Expected: FAIL (`Meaning` undefined).

- [ ] **Step 3: Implement** in `spec.py`. Matching regex per name: `(?<![A-Za-z0-9_])` + `re.escape(name)` + `(?![A-Za-z0-9_])`, `re.IGNORECASE`. Validate order inside `Spec.validate`: meaning keys and caps per label, then for each term: identifier key, non-empty `name` and `definition`, caps, `labels` non-empty and known, then `mentioned_labels(term.text(), self) - set(term.labels)` empty, else `SpecError(f"term {key}: mentions {sorted(missing)} outside its labels; add them to labels")`.

- [ ] **Step 4: Run** the same command. Expected: PASS. Then the full unit file: `uv run pytest -q tests/test_unit.py`.

- [ ] **Step 5: Commit** `git commit -m "feat: meaning and terms in the spec"`

### Task 2: diff reports meaning and terms

**Files:**
- Modify: `src/governed_ontology/spec.py` (`diff`)
- Test: `tests/test_unit.py`

**Interfaces:**
- Consumes: Task 1 `Meaning`, `Term`, `Spec.terms`.
- Produces: `Change` entries: `Change("changed", label, "meaning: description, synonyms, properties[name]")` listing only changed slots; `Change("added", "(term revenue)", "labels=['Order']")`, `Change("removed", "(term revenue)", ...)`, `Change("changed", "(term revenue)", "labels ['Order', 'Customer'] -> ['Order']", widens_access=True)`; text-only term edits give `Change("changed", "(term revenue)", "definition, expr")` with `widens_access=False`.

- [ ] **Step 1: Write failing test** `test_diff_reports_meaning_and_terms`: asserts the exact strings above, and that `widens_access` is True only for the shrinking `labels` change.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_unit.py -k diff_reports_meaning`. Expected: FAIL.
- [ ] **Step 3: Implement** inside `diff`: per common label compare meaning slots; after the label loop, compare `old.terms` and `new.terms` by key in sorted order.
- [ ] **Step 4: Run** `uv run pytest -q tests/test_unit.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: diff shows meaning and term changes"`

### Task 3: carry meaning and terms over a re-draft

**Files:**
- Modify: `src/governed_ontology/carry.py` (`carry_over`, `_merge`)
- Test: `tests/test_unit.py` (carry tests live there; follow the existing ones)

**Interfaces:**
- Consumes: Task 1.
- Produces: `carry_over` keeps a matched reviewed label's `meaning`, minus property descriptions for properties no longer kept; copies each reviewed term whose `labels` all map to labels in the result (renamed through the vertex/edge name map), else appends `f"term {key} (label {name} is gone)"` to `res.dropped`.

- [ ] **Step 1: Write failing tests** `test_carry_keeps_meaning_and_drops_gone_properties` and `test_carry_drops_terms_whose_label_is_gone`.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_unit.py -k carry`. Expected: the two new tests FAIL.
- [ ] **Step 3: Implement.** Copy terms before `out.validate()` so a dropped label never leaves a term behind.
- [ ] **Step 4: Run** `uv run pytest -q tests/test_unit.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: re-drafts keep reviewed meaning and terms"`

### Task 4: hand out meaning and terms by role

**Files:**
- Modify: `src/governed_ontology/governance.py` (SQL in `SCHEMA` after `label_shapes`, new `terms(conn, graph)`), `src/governed_ontology/mcp_server.py` (`Tools.labels`, new `Tools.terms`, `build`), `src/governed_ontology/api.py` (`GET /v1/terms`, openapi)
- Test: `tests/test_mcp.py`, `tests/test_postgres_store.py`, `tests/test_api.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - SQL `governed_ontology.terms_for(g text, who name) RETURNS jsonb`: same SECURITY DEFINER header and `session_user` check as `label_shapes_for`; returns `jsonb_object_agg(key, value)` over `s->'terms'` of the applied version where every element of `value->'labels'` resolves with `to_regclass(format('%I.%I', g, l))` and `has_table_privilege(who, ..., 'SELECT')`; `'{}'` when none. `governed_ontology.terms(g text)` is the SECURITY INVOKER wrapper with `current_user`.
  - `governance.terms(conn, graph) -> dict[str, dict]`, raising `GovernanceError("governance tables are not installed")` on `UndefinedFunction`, like `label_shapes`.
  - `Tools.labels()` items gain `description`, `synonyms`, `property_descriptions` when present.
  - `Tools.terms() -> list[dict]`: `[{"term": key, "name", "definition", "labels", "expr"?, "synonyms"?}]` sorted by key; MCP tool `terms` registered for both stores; `GET /v1/terms` returns `{"terms": [...]}`.

- [ ] **Step 1: Write failing tests.**
  - `tests/test_mcp.py::test_terms_and_meaning_follow_label_grants`: extend the `served` spec with meaning on `Customers` and two terms, one on `[Orders]` and one on `[Orders, Payments]`, approve and apply; `nina` (sales) gets only labels she reads with their meaning, and only the term whose labels she can all read; after `REVOKE SELECT ON shopgraph."Orders" FROM sales` both terms vanish for her.
  - Same test in `tests/test_postgres_store.py` on the `loaded` fixture.
  - Update the tool-list assertions in `tests/test_mcp.py:137` and the postgres-store list (`["diff","labels","neighbors","paths","spec","sql","terms","versions","whoami"]`).
  - `tests/test_api.py::test_terms_endpoint`: 200 and the same filtered list; unknown query args ignored as for `/v1/labels`.
- [ ] **Step 2: Run with Docker** `uv run pytest -q tests/test_mcp.py tests/test_postgres_store.py tests/test_api.py`. Expected: new tests FAIL.
- [ ] **Step 3: Implement.** `governance.install` re-runs `SCHEMA`, so existing installs get the function on the next `ontology install`; note this in CHANGELOG (Task 6).
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: terms tool and label meaning, filtered by the database"`

### Task 5: LLM describer and `init --llm-describe`

**Files:**
- Create: `src/governed_ontology/describe.py`
- Modify: `src/governed_ontology/cli.py` (`init` option and call after carry-over)
- Test: create `tests/test_describe.py` (reuse `FakeClient`/`reply` by importing from `tests.test_infer` or moving them to `tests/conftest.py`)

**Interfaces:**
- Consumes: Task 1, Task 3; `judge.make_client`, `judge._sdk`, `judge.LLMCallError`, `judge.NO_CREDENTIALS`, `judge.NAMING_MAX_TABLES`, `infer.column_samples`, `introspect.Table`.
- Produces:
  - `class ClaudeDescriber(model: str, effort: str = "low", client=None)` with `labels(prompt_tables: list[Table], spec: Spec, samples: dict[str, list[str]] | None) -> dict[str, dict]` (label → `{"description", "synonyms", "properties"}`) and `terms(spec: Spec, existing: list[str]) -> list[dict]`. Each call uses `client.beta.messages.create` with a JSON schema output, the same error handling as `ClaudeNamer.read`; a failed call raises `RuntimeError`.
  - `fill_meaning(spec: Spec, tables: dict[str, Table], describer, conn=None, schema: str = "", send_samples: bool = False) -> list[str]`: returns notes for stderr. Order: column comments fill empty property slots first (`by` gets `comment`); then batches of 30 tables (vertex labels on them plus edge labels whose `source.table` is in the batch) fill empty slots only; then one term call (or one per FK-connected group of at most 300 labels) adds terms whose key and `name` are new, after adding `mentioned_labels` to each term's `labels` and dropping terms with unknown labels. `by` is `comment`, `llm:<model>` or `comment+llm:<model>`. Answers for unknown labels or properties are dropped with a note. Ends with `spec.validate()`.
  - CLI: `init --llm-describe` (flag). Uses `--llm-backend`, `--llm-model`, `--llm-samples`. Runs after carry-over so reviewed text is kept.

- [ ] **Step 1: Write failing tests** in `tests/test_describe.py` (no DB):
  - `test_comments_fill_properties_before_the_llm`
  - `test_only_empty_slots_are_filled` (reviewed description kept, empty synonyms filled)
  - `test_batches_hold_at_most_30_tables_and_edges_ride_with_their_table` (65 tables → 3 label calls)
  - `test_unknown_labels_and_properties_are_dropped_with_a_note`
  - `test_terms_get_mentioned_labels_added_and_duplicates_dropped`
  - `test_samples_are_sent_only_when_asked`
  - `test_a_failed_call_raises_and_writes_nothing`
  - `tests/test_cli.py::test_init_llm_describe` with the client patched through `judge.make_client`
- [ ] **Step 2: Run** `uv run pytest -q tests/test_describe.py`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `describe.py` and the CLI option.
- [ ] **Step 4: Run** `uv run pytest -q tests/test_describe.py tests/test_unit.py`, then `tests/test_cli.py` with Docker. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: init --llm-describe drafts meaning and terms"`

### Task 6: docs and full verification

**Files:**
- Modify: `README.md`, `README.ko.md`, `README.zh-CN.md`, `docs/guide.md` (new section "Meaning and terms", `init --llm-describe` row, MCP `terms` row, REST row), `docs/design.md:21` (LLM inference is now in scope via `infer.py`; meaning layer added), `docs/security.md` (terms filtered by `terms_for`; term text check), `CHANGELOG.md` (Unreleased), `skills/*/SKILL.md`

- [ ] **Step 1: Write the docs.** Example spec block from the design doc section 05.
- [ ] **Step 2: Full suite with Docker** with coverage: `uv run pytest -q --cov=governed_ontology --cov-report=term | tail -5`. Expected: all pass, TOTAL ≥ 80%.
- [ ] **Step 3: Lint** `uvx ruff check src tests`. Expected: "All checks passed!"
- [ ] **Step 4: Identifier grep** against the private identifier list kept outside the repository. Expected: no hits.
- [ ] **Step 5: Commit** `git commit -m "docs: meaning layer"`
