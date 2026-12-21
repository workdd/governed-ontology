# governed-ontology and NVIDIA Auto Ontology

**English** | [한국어](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.ko.md)

| | Version compared | Source |
| --- | --- | --- |
| governed-ontology | 0.10.0 (commit `5a221ad`) | [github.com/workdd/governed-ontology](https://github.com/workdd/governed-ontology) |
| NVIDIA Auto Ontology | v1.4.0 (commit [`f6a2110`](https://github.com/NVIDIA/auto-ontology/tree/f6a21107b6da9522f470114262e692e54c0c796a), 2026-12-09) | [github.com/NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) |

Written on 2026-12-21 by the maintainer of governed-ontology. Read it with that in mind: every claim below links to the code, the docs or a measurement, and claims we could not check are marked **unverified**. Corrections are welcome as issues.

## In one line

They do different amounts of the job. **Auto Ontology generates** a semantic layer (terms, descriptions, joins, SQL attributes) from many kinds of database and answers questions over it with its own text-to-SQL agent. **governed-ontology governs** a graph built from one PostgreSQL schema: PostgreSQL enforces who may read each row, what the graph looked like on any date, and that someone other than the proposer approved each change. Auto Ontology drafts more; governed-ontology controls more of what happens to the draft afterwards.

## At a glance

| | governed-ontology 0.10.0 | Auto Ontology v1.4.0 |
| --- | --- | --- |
| **Purpose** | A governed graph projection of relational data: access, history and change approval for an ontology graph that agents query | Generate an ontology from enterprise metadata and answer analytics questions over it (text-to-SQL) |
| **Input sources** | One PostgreSQL schema: tables, keys, `SELECT` grants, column comments | 11 engines (PostgreSQL, MySQL, Databricks, Snowflake, ClickHouse, Trino, BigQuery, Kyuubi, HeavyDB, DuckDB, SQLite), query history where the engine exposes it, saved SQL, Ossie YAML |
| **How undeclared relations are found** | Naming conventions (written by you, or read once per schema by Claude), optionally LLM proposals per table or an LLM judge; every candidate must have at least 95% of its distinct values in a primary or unique key of the target | Per table, an LLM proposes foreign key candidates; across tables, embedding search plus an LLM pick, confirmed by comparing distinct values and a join that returns a row |
| **Run to run** | With `--naming FILE` and `--no-llm-describe`, `init` makes no LLM call, so the same schema and data give the same draft. With LLM options, drafts can differ (68 against 69 relations between two backends on BIRD dev). The applied graph changes only when a new spec version is approved | LLM calls in most compile steps, so a fresh run can give a different draft; how much it varies on public data is **unverified**. Every compilation re-selects which semantic foreign key each join uses |
| **Evidence kept per relation** | In the spec: method, share of values contained, values checked, the judge model, confidence and reason; `diff` marks the edge `[INFERRED]` for the approver | v1.4.0 stores the link (`column__semantic_fk`: column, attribute, `use_in_join_paths`), not how it was found. A pull request to persist that ([#645](https://github.com/NVIDIA/auto-ontology/pull/645)) was closed without merging |
| **Human review and approval** | The spec is versioned in the database; a version is proposed, approved by a role other than the proposer, certified at `min_approvals`, then applied. Triggers enforce it, not the client | Experts edit terms, descriptions, SQL attributes and relationships in the UI or API and mark them certified. Certification is a flag that marks an element as reviewed; it "doesn't change how the agent retrieves" ([architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md)) |
| **Where the result lives** | Apache AGE (Cypher), plain PostgreSQL tables (read-only SQL, neighbours, paths), or Neo4j Enterprise | PostgreSQL tables plus pgvector embeddings; import and export as Ossie YAML |
| **Access control** | PostgreSQL row-level security per label and per row (`row_acl`), readers taken from source grants, generated policies for unlabeled matches and edges, an `audit` that queries as each role | Application roles `admin` and `viewer` ([access.json](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/frontend/auth/access.json)), SSO, API tokens, and per-connection schema and table allow and deny lists. We found no per-user row filtering of source data in the docs (**unverified** in code) |
| **Point-in-time queries** | `as_of` (valid time) and `known_at` (load time) on AGE and plain PostgreSQL; not on Neo4j | Not documented |
| **Agents (MCP)** | MCP server that logs in as one database user (or one role per bearer token); read-only Cypher or SQL, `as_of`, terms and metrics; also a REST API | Read-only MCP server over the public API: term lookup, `check_answerable`, `ask_question` (answer, SQL and rows); REST API; web chat |
| **License** | Apache-2.0 | Apache-2.0 |
| **External LLM** | Optional. Drafting meaning and terms uses Claude by default (Anthropic SDK or the local `claude` CLI); `--no-llm-describe` and `--naming FILE` run without any. Only schema goes out unless `--llm-samples` is set | Required for compilation and for answering. Four model roles; NVIDIA endpoints by default, or any OpenAI-compatible endpoint, including self-hosted NIM |
| **Maturity** | Alpha. One contributor. Container image, Helm chart, read-only dashboard. Tested in CI on PostgreSQL 16 with AGE 1.6.0 and PostgreSQL 17 | Releases up to v1.4.0, Helm chart, SSO, web UI. 41 contributors on GitHub as of 2026-12-21 |

## Where governed-ontology is stronger

- **Access is enforced in the database, per row.** An agent connected through MCP gets exactly what its database role may read, through any Cypher shape; `audit` checks the graph against the approved spec as each role ([security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md)). Auto Ontology's roles decide what a user may do in the application; the docs do not describe filtering source rows per user.
- **Changes are approved, and the database enforces it.** A spec version cannot be applied until a different role approves it; this is a trigger, not a UI convention. Auto Ontology keeps human edits across compilations, except the choice of semantic foreign key for each join, which every compilation re-selects, so turning one off does not stick ([architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md#output-and-certification)).
- **Each inferred relation carries its evidence into review.** The approver sees the method, containment and judge reason next to the edge. In Auto Ontology v1.4.0 the stored link does not say how it was found.
- **History.** `as_of` and `known_at` answer what the graph said on a date and what was known then. Auto Ontology does not document anything similar.
- **Relation discovery on BIRD**, measured with the same Claude model behind every LLM call (Auto Ontology at commit `3997bd8`, 2026-11-24; [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)):

  | 70 databases, 637 declared keys | governed-ontology `--llm-naming` | Auto Ontology |
  | --- | --- | --- |
  | Keys found (recall) | 418 (66%) | 303 (48%) |
  | Precision | 93% | 89% |
  | LLM calls | 70 | 2,770 |
  | Time | 12 min | 152 min |

  Auto Ontology's calls also write terms, descriptions and SQL attributes, so the call counts compare cost, not the same work. Each arm ran once. Auto Ontology v1.4.0 is 269 commits after the commit measured, and it was **not re-run** on v1.4.0.
- **It can run with no LLM at all**, which makes the draft repeatable and keeps data inside the network.

## Where Auto Ontology is stronger

- **More sources.** 11 database engines against PostgreSQL only.
- **A fuller semantic layer from one run.** Terms with synonyms for every table, column descriptions, SQL attributes mined from query history, bridge tables, term families for copied schemas. governed-ontology drafts label meaning, terms, rules and metrics, but does not read query history.
- **It answers questions.** A text-to-SQL agent with chat, `check_answerable` and `ask_question` returns the answer, its SQL and its steps. governed-ontology serves the graph and its definitions; the agent that writes the query is yours. Auto Ontology's README reports first place on the BIRD-Interact and BEAVER leaderboards (**unverified** by us).
- **Keys that are not keys.** governed-ontology links only to a primary or unique key. On BIRD's hockey database, where the targets have no primary key or are part of a composite key, it found 0 of 40 keys and Auto Ontology found 7.
- **Model choice.** Any OpenAI-compatible endpoint, including self-hosted NIM, so the whole pipeline can run on-premises with a local model. governed-ontology's LLM options speak to Claude only.
- **Interchange.** Ossie YAML import and export; governed-ontology has its own spec format only.
- **Operations.** A web UI with chat, SSO, more releases and a larger contributor base. governed-ontology is alpha with one contributor, and its LLM options are experimental: the Anthropic SDK calls are tested only with a stub client ([guide.md](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations)).

## Where both are weak

- **Relations that live only in text.** Both tools need a column whose values match a key, so a relation that exists only as a mention inside free text is out of reach for both, by design (from each tool's docs; not measured).
- **LLM output varies.** Both put LLM calls in the drafting path. governed-ontology's LLM drafts vary (68 against 69 relations between two backends on BIRD dev); Auto Ontology was run once per database in the bench, so its run-to-run variance is not measured here. In both, a person should review relations before relying on them.
- **The answer key is incomplete.** BIRD's declared foreign keys miss some real references, so "wrong" edges include real ones for both tools, and BIRD's column names are cleaner than most legacy schemas. Read the recall above as optimistic for both.
- **No formal ontology.** Neither models class hierarchies or axioms. governed-ontology says so; in Auto Ontology's docs we found terms, term families and relationships, not class hierarchies (**unverified** in code).
- **Data sent to a model.** By default, governed-ontology sends schema to Claude and Auto Ontology sends schema and sampled values to its model endpoints. Auto Ontology can tag PII first (off by default); governed-ontology has no PII detection, so `--llm-samples` should stay off for personal data.

## Measurements

| What | Where it comes from | Result |
| --- | --- | --- |
| Relation discovery, both tools, same model | 70 public BIRD databases, this repository's [bench](https://github.com/workdd/governed-ontology/blob/main/bench/README.md), Auto Ontology commit `3997bd8` | Table above |

Every number on this page comes from public data or from the tools' own docs. We did not run a new head-to-head on the `demos/shop` data for this page: the BIRD bench already compares both on public data, and shop's relations are all declared.

## Which to use

| Situation | Use |
| --- | --- |
| Analysts ask business questions in natural language over many sources, and answers should come with SQL | Auto Ontology |
| Agents read data that different people may see differently, and a leak is the failure that matters | governed-ontology |
| Auditors ask who approved a change, or what the data said on a past date | governed-ontology |
| Sources are Snowflake, BigQuery, Databricks and others, not PostgreSQL | Auto Ontology |
| No external LLM is allowed | governed-ontology with `--naming FILE --no-llm-describe`, or Auto Ontology with a self-hosted model |
| Keys are composite or point at non-key columns | Auto Ontology finds more of them; governed-ontology `--llm-propose` handles composite keys (measured on BIRD dev only) |

### Using both

There is no converter between the two, so this is a manual path and we have **not tested it end to end**:

1. Run Auto Ontology on the source and read its semantic foreign keys and term descriptions.
2. Draft a governed-ontology spec with `init`, and add the relations Auto Ontology found that `init` did not, as edge labels by hand. Hand-added edges stay through later re-drafts with `--from-spec` while their columns exist.
3. Use Auto Ontology's descriptions as a starting point for each label's `meaning`, then review them.
4. Propose, approve and apply the spec; `load`; `audit`. From here, access, history and approval apply to every relation, wherever it came from.
5. Give agents that need governed access the governed-ontology MCP server. Auto Ontology can keep answering analytics questions where per-row access does not matter.

## Sources

- NVIDIA Auto Ontology v1.4.0: [README](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/README.md), [architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md), [authentication.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/authentication.md), [connections.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/connections.md), [mcp.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/mcp.md), [frontend/auth/access.json](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/frontend/auth/access.json), [schema migration](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/alembic/versions/c778a7d94c20_create_the_auto_ontology_schema.py) (`column__semantic_fk`), [pull request #645](https://github.com/NVIDIA/auto-ontology/pull/645) (closed, not merged)
- governed-ontology 0.10.0: [README](https://github.com/workdd/governed-ontology/blob/main/README.md), [guide.md: Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations), [guide.md: Meaning and terms](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#meaning-and-terms), [security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md), [infer.py](https://github.com/workdd/governed-ontology/blob/main/src/governed_ontology/infer.py)
- BIRD relation benchmark: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md); BIRD: [bird-bench.github.io](https://bird-bench.github.io/)
