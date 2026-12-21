# Vector candidates for relation inference (design)

Status: implemented (2026-12-22). Multi-schema (#174) and MariaDB sources (#178) landed first; the vector stage works on both source kinds.

## Problem

`init --infer` finds undeclared relations two ways without an LLM:

- `name_rule`: the column fits a naming pattern from `--naming`. Needs someone to write the patterns.
- `value_only`: the column's values are contained in a key of a compatible type. Containment alone is often coincidence (small integers fit many keys), so these are accepted only when a judge says yes, and the only judge today is an LLM (`--llm`).

On private data no external LLM is allowed. Then every `value_only` candidate ends as "needs a judge (--llm)", and a relation whose column name says nothing (`ref1`, `c_07`, a romanized abbreviation) is lost unless a person writes a pattern for it. On private dataset A, naming file A finds at most 5 or 6 of 10; the rest needed a hand-written file B.

## Goal

On private dataset A, with a generic naming file (the single pattern `{key}`, written without reading the data) plus `--vector`, find **8 or more of the 10 relations with 0 wrong** at the default threshold. 0.11.0 finds 5 with the generic file and 8 with a hand-written one.

What that takes: at threshold 0.95 the best possible is 8, because two answers have 84% and 93% containment. The generic file already finds 5. The vector stage must add the remaining 3: one self-reference whose name differs from its key, and the two code columns whose names differ from their key. Those two contain **one distinct value each**, so the `--min-distinct 3` rule that guards `value_only` would block them. The design therefore gives vector candidates their own `--vector-min-distinct` (default 1) and relies on the similarity floor and the density rule (below) to keep coincidences out, with `values_checked` in the evidence so a reviewer sees how thin it is. Whether that keeps 0 wrong is what the measurement must show; if it does not, the default goes back to 3 and the result is reported as is.

## Idea

A local embedding model supplies the semantic signal the LLM judge would. For every type-compatible (child column, parent key) pair that no name rule covers, embed both sides and score their similarity. A pair that is more similar than average, whose values are contained in the key above `--threshold`, and whose key is not a dense integer range becomes a `vector` candidate; the most similar one per column is kept. Similarity picks what to check; containment decides; a person approves.

```
columns ─┬─ name_rule (naming file) ─────────────┐
         ├─ vector: similarity z, dense-key rule ┼─> measure containment ─> threshold ─> draft edge with evidence ─> reviewed spec version
         └─ value_only (needs --llm judge) ──────┘
```

## What is embedded

Two short texts per column, embedded separately:

| Text | Content | Why |
| --- | --- | --- |
| Name text | `table <name stem>. column <name>. <comment>` (schema left out; prefixes from `--naming` removed when given) | Same-name and synonym references (`dept_code` vs `department.code`) |
| Value text | A profile of up to 200 distinct non-null values read once per column: the type category, distinct count, length range, the 3 most common value shapes (`A` letter, `9` digit, other characters kept, e.g. `AA999`), and up to 8 sample values cut to 20 characters | References whose names say nothing but whose values look like the key's |

`similarity = (name_similarity + value_similarity) / 2`, cosine on normalized vectors. Both parts go into the evidence so a reviewer can see which one carried the candidate.

The value text holds raw sample values. That is acceptable because the model runs on the same machine as `init` (or on a self-hosted server the operator names) and nothing leaves it; the texts and vectors are not written anywhere.

## Embedding model

`--vector-model` chooses the embedder. Nothing calls an external API by default.

| Value | What runs | Install |
| --- | --- | --- |
| `hash` (default) | Built in: hashed character 3-grams into 512 dimensions. Deterministic, no download. Catches shared spellings and value shapes, not meaning | none |
| `st:<name or path>`, e.g. `st:intfloat/multilingual-e5-small` | sentence-transformers, locally, on CUDA when present, else CPU. Multilingual (Korean values, romanized names), 118M parameters, 384 dimensions, about 0.5 GB | `governed-ontology[vector]` |
| `http://...` or `https://...` | An OpenAI-compatible `/v1/embeddings` endpoint the operator runs (text-embeddings-inference, vLLM) | none |

The `http` form exists for a GPU host. The docs say plainly that pointing it at a third-party API sends column values there; it is the operator's choice, never a default. The model name and backend go into the evidence (`embedder`).

Why `hash` is the default: on dataset A it reached the same 8 of 10 as e5-small, it needs no download or torch, it is deterministic, and CI can test it. A neural model helps where names are synonyms rather than spellings (`cust` and `customer` share letters; `부서` and `dept` do not). e5-small is the suggested `st:` model: multilingual, 118M parameters, a few seconds on a laptop CPU, and it fits in about 1 GB of GPU memory. Larger models (`BAAI/bge-m3`) work through `st:` with no code change.

## Storage: memory, not pgvector

Vectors live in memory for one `init` run. A schema has hundreds to a few thousand columns and a few hundred keys; the full similarity matrix is at most a few million dot products (numpy, under a second). pgvector would add an extension requirement on the graph database, a table to keep in sync with the source, and a stale-cache problem, for no gain at this size. Revisit only if a source reaches tens of thousands of columns or vectors must be reused across runs; then a `go_column_vectors` table with a `vector(384)` column in the graph database is the natural place.

## Candidate rules

Validated with a prototype on dataset A before implementation (read-only, no LLM; numbers below).

- Pool: the pairs `value_only` already measures (type-compatible child column and single-column parent key, primary or unique, no declared foreign key, no name rule). `infer` measures their containment today anyway, so the vector stage adds no queries beyond one read of up to 200 distinct values per column for its value text.
- Every pair in the pool gets `similarity` and `z`, its distance from the mean similarity of the pool in standard deviations. `z` makes the floor independent of the model: on dataset A e5-small put pairs between 0.90 and 0.99 while `hash` spread them from 0.3 to 0.94, and both ranked the right parent first.
- A pair becomes an accepted `vector` candidate when all of these hold:
  - `inclusion >= --threshold` (as for every method);
  - `z >= --vector-min-z` (default 0: more similar than the average pair);
  - `distinct >= --vector-min-distinct` (default 1, see Goal);
  - the parent key is not a dense integer range: for a numeric key, `distinct keys / (max - min + 1) < --vector-max-density` (default 0.5). A serial id fills its range, so any small integer column (a length, a page number, an order) is contained in it and containment proves nothing. On dataset A this one rule removed 10 of 11 wrong edges; every wrong edge was such a counter.
  - (for a reference to its own table, the general rule from #191 applies first: a column that equals its own row's key in half the rows or more is a copy of the key, not a reference. Dataset B showed the need for it.)
- Pairs that fail a vector rule stay `value_only` and go to the LLM judge when `--llm` is on, as today.
- One target per column, by the existing tie-break: `name_rule` and `llm_proposed` first, then `vector`, then `value_only`; among `vector` candidates the higher similarity wins. On dataset A this picks the department key for both code columns, whose single value is contained only there.
- There is no top-k: containment already narrows each column to the few parents that hold its values, and the similarity decides among those.

Prototype on dataset A, generic naming file (`{key}`), threshold 0.95, no LLM:

| Setting | Found of 10 | Wrong | Outside the list |
| --- | --- | --- | --- |
| 0.11.0, naming only | 5 | 0 | 0 |
| + vector, z >= 1, no density rule | 6 | 10 to 11 | 1 |
| + vector, z >= 1, density rule | 6 | 0 | 1 |
| + vector, z >= 0, density rule (`hash` or e5-small) | **8** | **0** | 1 |

The edge outside the list links two tables by a sparse id with 100% containment; it belongs to the group the person could not judge (the ids were missing from their export), so it is counted neither right nor wrong. The density rule has a cost: the likely real link from the same column to a table with a dense key is dropped, because a dense key cannot tell a reference from a counter.

## Evidence

```yaml
inferred:
  method: vector
  inclusion: 0.9876
  values_checked: 81
  similarity: 0.8412
  name_similarity: 0.7301
  value_similarity: 0.9523
  z: 1.84            # distance from the mean similarity of all scored pairs, in standard deviations
  embedder: st:intfloat/multilingual-e5-small
```

These go into the draft spec like every inferred edge. Nothing is applied until a person approves a version, so the edge reaches the graph only through review. No LLM is involved at any step, and `--vector` does not enable one.

## CLI

```
governed-ontology init --infer --vector [--vector-model st:intfloat/multilingual-e5-small]
                       [--vector-min-z 0] [--vector-min-distinct 1] [--vector-max-density 0.5] ...
```

Off by default. `--vector` without `--infer` is an error. The text report lists vector candidates with their similarity next to the inclusion.

## What it will not do

- **Relations with no key column.** If no column of the child holds the reference (dataset B's 14 such relations), there is nothing to compare, and this design does not invent one: containment is the gate.
- **Parents without a declared key.** The parent side must be a primary or unique key, as for the other methods, because the loader resolves edges by key.
- **Composite keys.** Single-column pairs only, like `value_only`.

## Tests

- Unit: the `hash` embedder is deterministic; value profiles; z; the density rule; method tie-breaks; evidence fields.
- Integration (Docker, synthetic): a schema whose reference columns have meaningless names (`r1`, `x_07`) pointing at code keys, plus small-integer decoys contained in several keys. With `--vector --vector-model hash` and no naming file, the real references are found, the decoys are not, and every accepted edge carries similarity and inclusion.
- The `st:` backend is tested only when sentence-transformers is installed (skipped in CI by default).
- CLI: `--vector` without `--infer` fails; `--vector` with `hash` writes `method: vector` edges.

## Measurement on private data

Same procedure as the Private datasets section: read-only source, `--no-llm-describe`, no external LLM, aggregate numbers only. Arms for dataset A (several schemas, char(n) keys now supported): naming A, naming B, `--vector` alone, naming A + `--vector`, at threshold 0.95 and 0.8, with `hash` and `st:` e5-small. Dataset B after MariaDB support, same arms where a naming file exists. Report found, wrong, and time per run.
