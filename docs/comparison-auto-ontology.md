# governed-ontology and NVIDIA Auto Ontology

**English** | [한국어](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.ko.md) | [简体中文](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.zh-CN.md)

| | Version compared | Source |
| --- | --- | --- |
| governed-ontology | 0.10.0 (commit `5a221ad`); the private datasets also with 0.11.0, 0.13.0, 0.15.0 and 0.16.0 | [github.com/workdd/governed-ontology](https://github.com/workdd/governed-ontology) |
| NVIDIA Auto Ontology | v1.4.0 (commit [`f6a2110`](https://github.com/NVIDIA/auto-ontology/tree/f6a21107b6da9522f470114262e692e54c0c796a), 2026-12-09) | [github.com/NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) |

Written on 2026-12-21 by the maintainer of governed-ontology. Read it with that in mind: every claim below links to the code, the docs or a measurement, and claims we could not check are marked **unverified**. Corrections are welcome as issues.

## In one line

They do different amounts of the job. **Auto Ontology generates** a semantic layer (terms, descriptions, joins, SQL attributes) from many kinds of database and answers questions over it with its own text-to-SQL agent. **governed-ontology governs** a graph built from PostgreSQL schemas: PostgreSQL enforces who may read each row, what the graph looked like on any date, and that someone other than the proposer approved each change. Auto Ontology drafts more; governed-ontology controls more of what happens to the draft afterwards.

## At a glance

| | governed-ontology 0.10.0 | Auto Ontology v1.4.0 |
| --- | --- | --- |
| **Purpose** | A governed graph projection of relational data: access, history and change approval for an ontology graph that agents query | Generate an ontology from enterprise metadata and answer analytics questions over it (text-to-SQL) |
| **Input sources** | PostgreSQL: one schema, or from 0.11.0 several schemas of one database; tables, keys, `SELECT` grants, column comments | 11 engines (PostgreSQL, MySQL, Databricks, Snowflake, ClickHouse, Trino, BigQuery, Kyuubi, HeavyDB, DuckDB, SQLite), query history where the engine exposes it, saved SQL, Ossie YAML |
| **How undeclared relations are found** | Naming conventions (written by you, or read once per schema by Claude), optionally LLM proposals per table or an LLM judge; every candidate must have at least 95% of its distinct values in a primary or unique key of the target | Per table, an LLM proposes foreign key candidates; across tables, embedding search plus an LLM pick, confirmed by comparing distinct values and a join that returns a row |
| **Run to run** | With `--naming FILE` and `--no-llm-describe`, `init` makes no LLM call, so the same schema and data give the same draft. With LLM options, drafts can differ (68 against 69 relations between two backends on BIRD dev). The applied graph changes only when a new spec version is approved | LLM calls in most compile steps, so a fresh run can give a different draft; how much it varies on public data is **unverified**. Every compilation re-selects which semantic foreign key each join uses |
| **Evidence kept per relation** | In the spec: method, share of values contained, values checked, the judge model, confidence and reason; `diff` marks the edge `[INFERRED]` for the approver | v1.4.0 stores the link (`column__semantic_fk`: column, attribute, `use_in_join_paths`), not how it was found. A pull request to persist that ([#645](https://github.com/NVIDIA/auto-ontology/pull/645)) was closed without merging |
| **Human review and approval** | The spec is versioned in the database; a version is proposed, approved by a role other than the proposer, certified at `min_approvals`, then applied. Triggers enforce it, not the client | Experts edit terms, descriptions, SQL attributes and relationships in the UI or API and mark them certified. Certification is a flag that marks an element as reviewed; it "doesn't change how the agent retrieves" ([architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md)) |
| **Where the result lives** | Apache AGE (Cypher), plain PostgreSQL tables (read-only SQL, neighbours, paths), or Neo4j Enterprise | PostgreSQL tables plus pgvector embeddings; import and export as Ossie YAML |
| **Access control** | PostgreSQL row-level security per label and per row (`row_acl`), readers taken from source grants, generated policies for unlabeled matches and edges, an `audit` that queries as each role | Application roles `admin` and `viewer` ([access.json](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/frontend/auth/access.json)), SSO, API tokens, and per-connection schema and table allow and deny lists. We found no per-user row filtering of source data in the docs (**unverified** in code) |
| **Point-in-time queries** | `as_of` (valid time) and `known_at` (load time) on AGE and plain PostgreSQL; not on Neo4j | Not documented |
| **Agents (MCP)** | MCP server that logs in as one database user (or one role per bearer token); read-only Cypher or SQL, `as_of`, terms and metrics; also a REST API | Read-only MCP server over the public API: term lookup, `check_answerable`, `ask_question` (answer, SQL and rows); REST API; web chat |
| **Terms and descriptions** | Drafted from column comments and an LLM by `init`; approved with the spec; shown per role by the database | Drafted by models from schemas, metadata and query history; certified by experts ([README](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md)) |
| **Runs as** | One Python package against your database; a container image and a Helm chart for the REST API and scheduled loads | Web app, backend, ingestion and MCP services ([README](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md)) |
| **License** | Apache-2.0 | Apache-2.0 |
| **External LLM** | Optional. Drafting meaning and terms uses the OpenAI-compatible endpoint you name, or Claude through the Anthropic SDK; with neither, or with `--no-llm-describe` and `--naming FILE`, it runs without any. Only schema goes out unless `--llm-samples` is set | Required for compilation and for answering. Four model roles; NVIDIA endpoints by default, or any OpenAI-compatible endpoint, including self-hosted NIM |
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

- **More sources.** 11 database engines against PostgreSQL and MariaDB/MySQL.
- **A fuller semantic layer from one run.** Terms with synonyms for every table, column descriptions, SQL attributes mined from query history, bridge tables, term families for copied schemas. governed-ontology drafts label meaning, terms, rules and metrics, but does not read query history.
- **It answers questions.** A text-to-SQL agent with chat, `check_answerable` and `ask_question` returns the answer, its SQL and its steps. governed-ontology serves the graph and its definitions; the agent that writes the query is yours. Auto Ontology's README reports first place on the BIRD-Interact and BEAVER leaderboards (**unverified** by us).
- **No naming conventions needed.** On a private legacy dataset it found 7 or 8 of 11 relations with no help. governed-ontology 0.15.0 finds 9 of 11 there only with naming conventions a person wrote after reading the column names, and 5 with a generic one; on a second private dataset, 15 of 26 with a hand-written file and none with the generic one. With local vector similarity (`--vector`, 0.16.0, no LLM) the generic file finds 10 of 11 and 21 of 26 (see Private datasets below).
- **Keys that are not keys.** governed-ontology links only to a primary or unique key. On BIRD's hockey database, where the targets have no primary key or are part of a composite key, it found 0 of 40 keys and Auto Ontology found 7.
- **Model choice.** Any OpenAI-compatible endpoint, including self-hosted NIM, so the whole pipeline can run on-premises with a local model. governed-ontology's LLM options speak to Claude only.
- **Interchange.** Ossie YAML import and export; governed-ontology has its own spec format only.
- **Operations.** A web UI with chat, SSO, more releases and a larger contributor base. governed-ontology is alpha with one contributor, and its LLM options are experimental: the Anthropic SDK calls are tested only with a stub client ([guide.md](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations)).

## Where both are weak

- **Relations that live only in text.** Both tools need a column whose values match a key, so a relation that exists only as a mention inside free text is out of reach for both, by design (from each tool's docs; not measured).
- **LLM output varies.** Both put LLM calls in the drafting path. governed-ontology's LLM drafts vary (68 against 69 relations between two backends on BIRD dev); Auto Ontology was run once per database in the bench; on the private datasets below, three runs found 8, 8 and 7 of 11 relations on one and 15, 9 and 12 of 26 on the other. In both, a person should review relations before relying on them.
- **The answer key is incomplete.** BIRD's declared foreign keys miss some real references, so "wrong" edges include real ones for both tools, and BIRD's column names are cleaner than most legacy schemas. Read the recall above as optimistic for both.
- **No formal ontology.** Neither models class hierarchies or axioms. governed-ontology says so; in Auto Ontology's docs we found terms, term families and relationships, not class hierarchies (**unverified** in code).
- **Data sent to a model.** By default, governed-ontology sends schema to Claude and Auto Ontology sends schema and sampled values to its model endpoints. Auto Ontology can tag PII first (off by default); governed-ontology has no PII detection, so `--llm-samples` should stay off for personal data.

## Measurements

| What | Where it comes from | Result |
| --- | --- | --- |
| Relation discovery, both tools, same model | 70 public BIRD databases, this repository's [bench](https://github.com/workdd/governed-ontology/blob/main/bench/README.md), Auto Ontology commit `3997bd8` | Table above |
| Relation discovery on a private legacy PostgreSQL dataset | governed-ontology 0.10.1, 0.11.0, 0.15.0 and 0.16.0, run for this page on 2026-12-22; Auto Ontology app 1.3.0 runs from 2026-11-23 and 24, reused | Private datasets, below |
| Relation discovery on a private MariaDB dataset | governed-ontology 0.13.0, 0.15.0 and 0.16.0, run for this page on 2026-12-22; Auto Ontology runs from 2026-11, reused | Private datasets, below |

The BIRD numbers come from public data. The private numbers are aggregates only; we cannot publish the data, so they cannot be reproduced from this repository. We did not run a new head-to-head on the `demos/shop` data for this page: the BIRD bench already compares both on public data, and shop's relations are all declared.

### Relation discovery on BIRD

Both tools find relations that a schema does not declare, so that is where we measured them: 70 public [BIRD](https://bird-bench.github.io/) databases (10 dev, 60 train) with their foreign keys removed and used as the answer key (637 column pairs), the same Claude model behind every LLM call.

![637 declared keys in 70 BIRD databases: governed-ontology found 418, Auto Ontology 303; LLM calls 70 against 2,770](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg)

- Of the 637 declared keys, governed-ontology found 418 (66%) and Auto Ontology 303 (48%). Both found 249, governed-ontology alone 169, Auto Ontology alone 54, and both missed 165.
- Precision: 93% against 89% (31 and 37 wrong edges). Some wrong edges are real references that BIRD does not declare, such as `tags.wikipostid -> posts.id`.
- LLM calls: 70 against 2,770; 12 minutes against 152. Auto Ontology's calls also write terms, metrics and descriptions; governed-ontology writes those with `--llm-describe`, on by default since 0.6.0; this comparison ran without it.

![Recall per database: governed-ontology higher on 31, equal on 30, Auto Ontology higher on 9](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg)

- Per database, governed-ontology found more of the keys in 31, Auto Ontology in 9, and they tied in 30.
- Where governed-ontology falls behind, the key points at a column that is not a primary or unique key (it links only to those), is composite, or is named after its own table, such as `c_nationkey -> n_nationkey`. Cases and every database: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md).

The same comparison as a graph, on codebase_community (every database: [bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)):

![codebase_community table graph, each key coloured by which tool found it](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg)

- Both tools found the keys into `users`. Auto Ontology missed four keys into `posts`, among them the self-reference `posts.parentid`; governed-ontology found all 13.
- Other arms, on the 10 dev databases: `--llm-propose` (one call per table, 68) finds one more key; adding the LLM judge (`--llm`) found the same keys with 367 more calls ([bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)).
- Measured after [#38](https://github.com/workdd/governed-ontology/issues/38), with no naming rule in the code. The dev results for Auto Ontology are the earlier run; the train databases ran with the same Auto Ontology commit. Read the recall as optimistic: BIRD's column names are cleaner than most legacy schemas. The naming step was designed after earlier runs on the 10 dev databases; the 60 train databases were not used before this run.

Method, caveats and the commands to reproduce: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md).

## Private datasets

BIRD's names are cleaner than most legacy schemas, so we also compared the tools on two private datasets. Their names, owners, tables and columns stay off this page; it gives only their shape and aggregate results. On private data governed-ontology ran with no external LLM (`--naming FILE --no-llm-describe`), so the LLM options are **not measured** here. The Auto Ontology numbers come from earlier runs by the same maintainer and were **not re-run** for this page; their stored results were re-scored when the answer lists grew.

**The answer lists grew on 2026-12-22.** `--vector` had accepted 6 edges outside the lists, 1 on dataset A and 5 on dataset B. An AI agent, not a person, judged each one from evidence in the data: the share of values in the key, the names and sample values of both columns, the cardinality, whether the target is a key, and whether other columns of the linked rows agree. It judged all 6 right, none wrong and none unclear, so A went from 10 to 11 relations and B from 21 to 26, and every row below is scored on the longer lists. Read the new counts with two cautions. The added relations are ones governed-ontology found, which favors it. And 4 of the 5 on B repeat a relation already on the list through a second column with the same values, so B's section also gives the count without them.

### Dataset A: legacy PostgreSQL with code keys and no foreign keys

| Trait | Value |
| --- | --- |
| Engine and size | PostgreSQL 17; 11 tables in 3 schemas, 119 columns, 76,672 rows (13 to 21,623 per table) |
| Keys | Every table has a primary key; no foreign key is declared for any relation in the answer list. Most keys are short fixed-length codes (`char(3)` to `char(7)`), and the columns that reference them are `varchar` |
| Names | Abbreviated column names, some English and some romanized Korean; text values such as names are Korean, the codes are ASCII |
| Relation shapes | 6 references with the same name as the key, 2 self-references (parent and virtual parent), 2 references whose name differs from the key, and 1 (added on 2026-12-22) with the same name as the keys of three tables. 5 of the 11 cross schemas. 2 point at one distinct value only (124 rows, one code) |
| Privacy | Personal fields were masked before either tool read the data; both tools read the same masked copy |
| Answer list | 11 relations whose values link. A person checked 10: 7 from Auto Ontology's first run and 3 added by hand. The person judged 21 candidates; the other 11 are left out (8 could not be judged because ids were missing from the export, 2 duplicate a code relation through a name column, 1 is empty). Because the list started from Auto Ontology's output, a relation both tools miss would not be on it. An agent added the 11th, which `--vector` found (below) |

| 11 relations in the answer list | Found | Wrong | LLM calls | Time per run |
| --- | --- | --- | --- | --- |
| Auto Ontology app 1.3.0 (commit `fc43a826`), Claude through the `claude` CLI, 3 runs | 8, 8, 7 (10 in the union, 5 in all three) | 0 | 62, plus 67 embedding calls | About 3 min (compile) |
| governed-ontology 0.10.1, one schema per spec, naming file A / B | 0 / 1 | 0 | 0 | About 3 s |
| governed-ontology 0.11.0, the three schemas in one spec, naming file A / B | 5 / 8 | 0 | 0 | About 9 s |
| The same, with `--threshold 0.8` instead of the default 0.95, naming file A / B | 6 / 10 | 0 | 0 | About 9 s |
| governed-ontology 0.15.0, the three schemas in one spec, naming file A / B | 5 / 9 | 0 | 0 | About 1 s |
| The same, with `--threshold 0.8`, naming file A / B | 6 / 10 | 0 | 0 | About 1 s |
| governed-ontology 0.16.0, naming file A with `--vector` (`hash` or e5-small, the same result) | 10 | 0 | 0 | About 14 s (`hash`), 22 s (e5-small) |
| The same, with `--threshold 0.8` | 11 | 0 | 0 | About 14 s, 22 s |

- **Naming file A** has one pattern, `{key}` (a reference has its key's name), written without reading the data. **File B** adds prefixes for the two self-references and one pattern and alias for the two code columns whose names differ from their key. The maintainer wrote B after reading the column names and knowing the answer list existed, so B is the upper end of what a person writes by hand.
- The second run used Auto Ontology with an unmerged pull request ([#647](https://github.com/NVIDIA/auto-ontology/pull/647)) applied; the other two did not. The maintainer's notes record a fourth run with 5 of the first 10 whose result file was overwritten (**unverified**). The first run also found the relation added on 2026-12-22, so it went from 7 to 8. The other two sent the same column to a sibling table that holds the same ids, and the first run proposed one more link between those tables; these were not judged and are counted neither right nor wrong. Auto Ontology's LLM call count and time are from one run's log.
- governed-ontology made no LLM call, so its result is the same every run. Its time is the whole `init`, including reading the schema over an SSH tunnel; 0.11.0 reads three schemas and measures more candidates, so it takes longer. 0.15.0 no longer reads the values of candidates without a name rule when there is no judge ([#193](https://github.com/workdd/governed-ontology/issues/193)), so it takes about 1 s. Both were installed from PyPI and read the source as it is, in a read-only session.
- **`--vector`** (0.16.0, [guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#vector-candidates-no-llm)) scores every candidate whose values sit in a key but whose name fits no rule, with an embedding model that runs on the same machine, and accepts it when it is more similar than the average pair and its key is not a dense integer range. It ran with the built-in `hash` embedder and with `intfloat/multilingual-e5-small` through sentence-transformers on a laptop CPU; both accepted the same edges. It reads the values that 0.15.0 skips without a judge, so it takes longer. The 0.16.0 rows were first run from the pull request's code; the `hash` rows gave the same result with the released 0.16.0 from PyPI.
- **The added relation** links pieces of text to the text they were cut from, by an id. The agent judged it right: all 256 values are in the target's primary key, all 256 linked pairs agree on the document and the page, and 254 of the 256 pieces start with text found in the row they point at. The person had left out the group of tables it belongs to, because the ids those candidates needed were missing from the export; this pair's ids are present. Without `--vector`, no version accepts it with either naming file, because three tables have a key with that name.

What this shows:

- **From 0.10.1 to 0.11.0, governed-ontology went from 0 or 1 of 11 to 5 or 8, with nothing wrong.** Two limits explained the gap, and 0.11.0 removes both. A spec now reads several schemas ([#173](https://github.com/workdd/governed-ontology/issues/173)), and 5 of the 11 relations cross schemas. A `varchar` column is now compared with a `char(n)` key without the padding ([#171](https://github.com/workdd/governed-ontology/issues/171)), which 3 of the 11 need.
- **With file B, 0.11.0 finds 8 of 11 at the default threshold, against Auto Ontology's 8, 8 and 7.** One of the three it misses is the relation only `--vector` finds; the other two have 26 of 31 (84%) and 13 of 14 (93%) distinct values in their key. At `--threshold 0.8` it finds 10 and nothing wrong here. The default stays 0.95: what 0.8 adds on other data is not measured, and Auto Ontology's own value check rejected the 84% relation in at least one run.
- **0.15.0 finds 9 of 11 with file B at the default threshold.** The relation that was at 13 of 14 (93%) had one value made only of spaces; 0.15.0 does not count empty or whitespace-only strings as values ([#186](https://github.com/workdd/governed-ontology/issues/186)), so it is 13 of 13. The 84% relation still needs `--threshold 0.8`. Nothing else changed: every table here declares its key, so 0.15.0's keys from the data do not apply.
- **With `--vector`, the generic file A finds one more than the hand-written file B finds without it: 10 of 11 at the default threshold and all 11 at 0.8, with nothing wrong and no LLM call.** The vector stage adds the two self-references, the two code columns whose names differ from their key, and the link between pieces of text and their source. Without its dense-key rule a prototype accepted 10 wrong edges, all counters (lengths, page numbers) contained in serial ids.
- **The weak spots are the naming file and thin evidence.** Auto Ontology needs no naming file; with file A alone governed-ontology finds 5, or 6 at 0.8, and `--vector` closes that gap here. The two code columns that `--vector` adds have one distinct value each and a similarity only just above the average pair (`z` between 0.05 and 0.5), so a reviewer gets thin evidence for them. The two relations that point at one distinct value pass a name rule on 1 of 1 values, which is weak evidence for a reviewer.

### Dataset B: MariaDB, every column a string, no declared keys

| Trait | Value |
| --- | --- |
| Engine and size | MariaDB 11.4; 33 tables in 3 databases, 474 columns, 2,674 rows (1 to 940 per table) |
| Origin | An export of an operational database, loaded unchanged: every column is a string (`varchar` or `longtext`) and no table declares a primary, unique or foreign key. Auto Ontology read the same rows from a PostgreSQL copy in 2026-11; governed-ontology read them from MariaDB, which 0.13.0 supports ([#178](https://github.com/workdd/governed-ontology/pull/178)) |
| Answer list | 26 relations that use the source's columns as they are and whose values link (checked against the data): the first 21, and 5 that `--vector` found and an agent judged right (below). Also 14 relations with no key column in the source |

| 26 relations in the answer list | Found | Wrong | LLM calls | Time per run |
| --- | --- | --- | --- | --- |
| Auto Ontology, Claude, 3 runs (2026-11; the exact commit is not in our notes) | 15, 9, 12; 0 of the 14 | 0 | Not in our notes | About 460 s and US$2.65 |
| governed-ontology 0.13.0, the source as it is, naming file A / B | 0 / 0 | 0 | 0 | About 1 to 6 s |
| governed-ontology 0.13.0, keys declared from the data (see below), naming file A / B | 0 / 12 | 4 / 6 | 0 | About 80 s |
| The same, with `--threshold 0.8`, naming file A / B | 0 / 14 | 6 / 6 | 0 | About 80 s |
| governed-ontology 0.15.0, the source as it is (keys found in the data), naming file A / B | 0 / 15 | 0 / 0 | 0 | About 1.5 s |
| The same, with `--threshold 0.8`, naming file A / B | 0 / 16 | 0 / 0 | 0 | About 1.5 s |
| governed-ontology 0.15.0, keys declared from the data (as for 0.13.0), naming file A / B | 0 / 15 | 6 / 0 | 0 | About 1.5 s |
| governed-ontology 0.16.0, the source as it is, naming file A / B with `--vector` (`hash` or e5-small, the same result) | 21 / 21 | 0 / 0 | 0 | About 95 s (`hash`), 105 s (e5-small) |
| The same, with `--threshold 0.8`, naming file A / B | 22 / 22 | 0 / 0 | 0 | About 95 s, 105 s |
| governed-ontology 0.16.0, keys declared from the data, naming file A / B with `--vector` | 15 / 21 | 6 / 0 | 0 | About 90 s, 100 s |

- **As it is, 0.13.0 finds nothing.** A table becomes a vertex only through a primary key, and none of the 33 declares one, so there is nothing to relate. Auto Ontology judges uniqueness from the data instead and needs no declared key. **0.15.0 does too** ([#188](https://github.com/workdd/governed-ontology/issues/188)): a table that declares no key gets a primary key from a column that is distinct, not null and not blank in every row, marked in the spec as found in the data. All 33 tables got one, the same column the script below chose for 32 of them.
- **Keys declared from the data** is a copy of the 33 tables in which a script declared, without looking at the answer list, a primary key on the first column whose values are all distinct and non-null (conventional identifier names first), and a unique key on every other such column. Every table got a primary key. This is what a person preparing the source for governed-ontology would do, so it is an upper end for the tool as it is.
- **Naming file A** is again only `{key}`. **File B** adds three patterns (`{table}_id`, `{table}_{key}`, `{table}`) and one alias, written by the maintainer after reading the column names and knowing the answer list existed.
- **Wrong** counts accepted relations that are not real. For 0.13.0: with file A, 4 (6 at 0.8) take a column of the answer list to a table that shares its key values but is not the one referenced. With file B, 5 take a table to itself through a column that repeats its own row's key, and 1 matches on an empty string, the only value the two columns share. Besides these, 7 or 8 accepted relations with file B (8 or 9 with A) are outside the answer list but link by value; like Auto Ontology's other links on dataset A, they were not judged and are not counted as wrong.
- **0.15.0 removes each kind of wrong relation with a rule that does not depend on this dataset.** A self-reference is rejected when the column equals its own row's key in at least half of its rows ([#191](https://github.com/workdd/governed-ontology/issues/191)); empty and whitespace-only strings are not values (#186); and a unique key found only in the data does not make its table the owner of a key name, so the bare `{key}` pattern no longer sends references to a side table that holds one row per parent row (#188). On the source as it is, 0.15.0 accepts no relation outside the answer list with either file. In the copy with keys declared from the data, those declared unique keys are trusted, so file A still sends 6 references to that side table, and both files accept 9 relations outside the list that link by value, not counted as wrong; file B has none wrong.
- The time is the whole `init` over an SSH tunnel. For 0.13.0, most of it was the value check of candidates that have no name rule and were then rejected for want of a judge (`--llm`); 0.15.0 skips that check without a judge (#193). The source was read by a login with `SELECT` only.
- The 0.16.0 rows were measured on 2026-12-22 on a rebuild of the same rows from the same export (and the same key script for the prepared copy), from the pull request's code; without `--vector` it gave the same results as the 0.15.0 rows. The released 0.16.0 from PyPI gave the same results on the source as it is with `hash`. `--vector` reads the values of every name-less candidate, which 0.15.0 skips without a judge, so a run takes about 90 s again. **No edge the vector stage accepted was wrong**: the 6 wrong with file A on the prepared copy are the name-rule ones of the 0.15.0 row.
- **The 5 added relations** all have 100% of their values in the target's key, and the agent judged each one right. Four are an owner column, under a second name, that points at the table of owners. In every row it equals the owner column already on the list, so it is a true reference but no new fact. The fifth points from a record to the record it was copied from: 40 of 940 rows have it, none points at itself, and in all 40 the source is older, no larger, and has the same owner and type. **Counting each relation once** gives a list of 22: `--vector` finds 17 on the source as it is (18 at 0.8), file B without it 15 (16 at 0.8), and Auto Ontology 15, 9 and 12. None of Auto Ontology's three stored results holds any of the 5.

What this shows:

- **0.13.0 needed the source prepared first; 0.15.0 does not.** On the source as it is, with a hand-written naming file, 0.15.0 finds 15 of 26 at the default threshold and 16 at 0.8, at the top of Auto Ontology's range of 9 to 15, with nothing wrong. 0.13.0, on a prepared copy, found 12 and 14 with 6 wrong.
- **The naming file still matters without `--vector`.** With the generic file A, 0.15.0 finds none of the 26 (and nothing wrong): the references are named after their target table (`{table}_id`), not after the key. Auto Ontology needs no naming file.
- **With `--vector` it does not here.** On the source as it is, the generic file A with `--vector` finds 21 of 26 (22 at 0.8) with nothing wrong and no LLM call, as many as the hand-written file B with `--vector`, and above Auto Ontology's 9 to 15. The misses below are about values and keys, which a similarity score cannot change.
- **The misses are evidence the tool asks for, not names.** Of the first 21 relations, file B without `--vector` misses 6 at the default threshold: 2 point at a column that is not unique in the data (so not a key), 2 hold a list of ids in one string, 1 has 82% of its distinct values in the key (found at 0.8), and 1 fits no name rule in file B and needs a judge. Blank values no longer count, so three relations that were at 67% and 92% now link fully.
- **Data quirks that made wrong relations in 0.13.0 are now rules:** columns that copy their own row's key, empty strings taken as values, and keys that only look unique in a small side table. A reviewer still reads every inferred relation and every key found in the data; `diff` marks both `[INFERRED]`.
- Neither tool recovered a relation that has no key column, and `--vector` does not either: it only scores columns that hold the reference.


## Which to use

| Situation | Use |
| --- | --- |
| Analysts ask business questions in natural language over many sources, and answers should come with SQL | Auto Ontology |
| Agents read data that different people may see differently, and a leak is the failure that matters | governed-ontology |
| Auditors ask who approved a change, or what the data said on a past date | governed-ontology |
| Sources are Snowflake, BigQuery, Databricks and others, not PostgreSQL or MariaDB/MySQL | Auto Ontology |
| No external LLM is allowed | governed-ontology with `--naming FILE --no-llm-describe`, plus `--vector` for columns whose names fit no rule; or Auto Ontology with a self-hosted model |
| Legacy PostgreSQL with code keys, no foreign keys, and nobody to write naming conventions | Either: on dataset A Auto Ontology found 7 or 8 of 11 with no help, governed-ontology 0.16.0 10 with a generic naming file and `--vector`, the same every run |
| A source with no declared primary keys at all, such as an export loaded as strings | Either, if someone can write the naming conventions: on dataset B governed-ontology 0.15.0 found 15 of 26 as it is, with a hand-written naming file and nothing wrong, and Auto Ontology 9 to 15 with none. Without that file, governed-ontology 0.16.0 with `--vector` found 21 with the generic file and nothing wrong; without `--vector`, none |
| The same, and someone can write the schema's naming conventions | Either: governed-ontology 0.15.0 found 9 of 11 on dataset A with no LLM call (10 at `--threshold 0.8`), and the result is the same every run |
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
