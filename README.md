# governed-ontology

<!-- mcp-name: io.github.workdd/governed-ontology -->

**English** | [한국어](https://github.com/workdd/governed-ontology/blob/main/README.ko.md) | [简体中文](https://github.com/workdd/governed-ontology/blob/main/README.zh-CN.md)

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)
[![governed-ontology MCP server](https://glama.ai/mcp/servers/workdd/governed-ontology/badges/score.svg)](https://glama.ai/mcp/servers/workdd/governed-ontology)

**Connect AI agents to your PostgreSQL through MCP, and they see only what their database role may read.** One command, `governed-ontology quickstart`, turns a schema into a graph with descriptions and business terms, approved and loaded, and prints the `claude mcp add` line.

**Build an ontology graph from your relational database, on [Apache AGE](https://age.apache.org/) or on plain PostgreSQL with no extension, and govern it:** who may see each node, what the graph looked like on any date, and who approved each change.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="The same Cypher query returns different rows for sales_north, is denied for support, and returns January's names with as_of" width="100%"></p>

**[Live demo](https://workdd.github.io/governed-ontology/)**: the access and time scenarios in the dashboard, built from a real PostgreSQL by CI.

**Status: alpha.** Every release is tested in CI on PostgreSQL 16 with AGE 1.6.0, and on PostgreSQL 17 without AGE for the plain store. Reader roles cannot reach hidden rows, edges or paths through any Cypher shape, nor learn a hidden value from an error. They can still see catalog metadata that PostgreSQL shows to every role: approximate row counts, label names, policy text and role names. Superusers, table owners and roles in `vle_roles` are trusted with the whole graph. The LLM options of `init` are experimental. Details: [threat model](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model). Found a way around it? See [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md).

**Scope.** A governed graph projection of relational data: tables and keys become labels and edges, and access, history and change approval come with them. On top of that mapping it keeps what labels mean and the business terms defined on them, drafted by an LLM and approved like the rest of the spec; each role gets only the meaning of labels it can read. It does not model ontological constraints such as class hierarchies or axioms.

**Graph stores.** The graph lives in Apache AGE, queried with Cypher, or in plain PostgreSQL tables, queried with read-only SQL plus neighbour and path lookups. The plain store needs no extension, so it runs on managed PostgreSQL services where AGE cannot be installed. Both use the same spec, approval, row-level security, history and audit; a database without AGE gets the plain store with nothing to configure ([guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql)). A graph can also live in Neo4j Enterprise, where Neo4j's own privileges enforce access and approval, the load log and role membership stay in PostgreSQL ([guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise)). It can live in Memgraph Enterprise the same way, with label-level access only ([guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise)).

| Store | Queries | Access enforced by | `as_of`, `known_at` |
| --- | --- | --- | --- |
| Apache AGE | Cypher | PostgreSQL row-level security | Yes |
| Plain PostgreSQL | Read-only SQL, neighbours, paths | PostgreSQL row-level security | Yes |
| Neo4j Enterprise 5.26 | Cypher | Neo4j label and property privileges | Yes: each instant reads a copy of the graph at that instant, built on first use |
| Neo4j Community | Not supported | None: Community has no roles, so it cannot keep readers apart. `apply` refuses it | |
| Memgraph Enterprise 3.15 | Cypher, no `CALL` | Memgraph label and edge type privileges, no row ACL. Not measured by this project (licence); `apply` probes every reader on your instance before use | No: the current graph only |
| Memgraph Community | Not supported | None: no privileges or impersonation without a licence key. `apply` refuses it | |
| SQL Server 2022 graph tables | Not supported | Row-level security, but a reader can read hidden rows through errors in its own `WHERE` clause ([findings](https://github.com/workdd/governed-ontology/blob/main/docs/sqlserver.md)) | |

Neo4j and Memgraph support is Enterprise only: their Community editions give no isolation between readers.

**Sources.** The relational source that `init`, `grants`, `load` and `simulate` read can be PostgreSQL or MariaDB/MySQL; the graph stays in one of the stores above.

| Source | `--source` | Readers come from | Tested in CI |
| --- | --- | --- | --- |
| PostgreSQL | `postgresql://...` | table ACLs (`SELECT` grants) | PostgreSQL 16 and 17 |
| MariaDB, MySQL | `mysql://user:password@host:3306/database`, needs `pip install 'governed-ontology[mariadb]'` | `mysql.tables_priv`, `mysql.db`, `mysql.columns_priv`: give the login `SELECT` on them, or readers are reported as unconfirmed and `load` never revokes on them | MariaDB 11.4; MySQL uses the same driver and catalog, not run in CI |

On MariaDB a database plays the part of a schema (`--schema` defaults to the DSN's database), a grantee's host is dropped (`'alice'@'%'` reads as the role `alice`, which must exist in the graph database), and relations are checked with exact, case-sensitive comparison, as graph keys are ([guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources)).

## Why

Turning on row-level security for AGE's label tables is not enough. Measured on PostgreSQL 16 with AGE 1.6.0, a role that may not see a row can still reach it through:

- **`MATCH (n)` without a label.** It reads the parent table `_ag_label_vertex`, where the label tables' policies do not apply.
- **`MATCH ()-[e]->()`.** It reads the parent edge table, and an edge whose endpoint is hidden still returns that vertex's id.
- **Variable-length paths and graph stats** (`[*2]`, `vertex_stats`, `age_graph_stats`). They read AGE's global graph cache, which ignores row-level security, so a path walks through hidden vertices. AGE master fixed this in [apache/age#2561](https://github.com/apache/age/pull/2561); no release includes it yet (1.8.0 and earlier do not).

governed-ontology generates the policies that close the first two, revokes the functions behind the third, and `audit` queries the graph as each reader in the approved spec (`--role` adds others) and compares what it sees with what the spec allows. The measurements: [why the access policy is generated](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated).

## What it does

| | |
| --- | --- |
| **Ontology from the source** | Tables become vertex labels, foreign keys become edge labels, and the source's `SELECT` grants become each label's readers. |
| **Relations nobody declared** | Columns that reference another table without a foreign key are found by the schema's own naming conventions, which Claude reads once or you write, and confirmed against the data; Claude can judge the ones whose names say nothing. Each inferred edge carries its evidence into review. |
| **Chunks that keep their document's access** | `row_acl: {from: EDGE}` gives each retrieval chunk the access of the document it came from, through an edge, with history: when a document is shared, its chunks follow from that time on. [Example](https://github.com/workdd/governed-ontology/tree/main/demos/notes) |
| **Access that holds on every Cypher path** | Generated row-level security covers labeled and unlabeled matches, edges and their endpoints, and denies the AGE functions that ignore RLS. A source column can decide which role sees each row. With indexes, a reader's one-customer query on 2,000 customers and 10,000 orders takes 5 ms ([limits](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#limits)). |
| **Any point in time** | Each load keeps changed vertices and edges as new versions, starting at a source change-time column such as `updated_at` when the label names one. One setting, `governed_ontology.as_of`, turns every query into a query on the past. |
| **Approved ontology changes** | New ontology versions are proposed, approved by someone else and certified before they can be applied. PostgreSQL enforces this, not the client. |
| **Meaning that follows access** | `init` drafts descriptions, synonyms and business terms such as monthly revenue, from column comments first, with Claude by default (`--no-llm-describe` skips it). They are approved with the spec, and the database hands each role only the descriptions of labels it can read and only terms whose labels it can all read. |
| **Leak audit** | `audit` queries the graph as each role and compares the result with what the approved spec allows, and reports grants the spec does not list. |

## For LLM agents

`governed-ontology mcp` serves the graph to Claude Code, Claude Desktop, Cursor or any MCP client. It logs in as one database user and never changes role, so the limit lives in PostgreSQL, not in the prompt: an agent talked into asking for hidden rows gets a permission error or no rows, exactly as that user would. Queries are read-only Cypher, and `as_of` lets the agent answer about the past. Services that do not speak MCP get the same tools over HTTP from `governed-ontology api`, with an OpenAPI document and a bearer token ([REST API](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-a-service-rest-api)). Two agent skills ship in [skills/](https://github.com/workdd/governed-ontology/tree/main/skills): `governed-ontology-build` walks an agent through draft, review, approval, apply, load, audit and upkeep, and `governed-ontology-query` through querying over MCP and reading denied or empty results. Setup: [use it from an agent](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-an-agent-mcp).

## Quick start

On your own database, one command takes a schema to a graph an agent can query:

```bash
pip install governed-ontology
ant auth login                                  # or ANTHROPIC_API_KEY: init asks Claude
governed-ontology quickstart --dsn postgresql://... --schema shop --graph shopgraph
```

It drafts the spec from the schema and its grants, approves version 1 as a separate approver role, applies the access policy, loads the rows, and prints a `claude mcp add` command that connects as one of the reader roles. Before other people rely on the graph, set `governance.approvers` to real reviewers.

Each step on its own, for a graph others will use:

```bash
pip install governed-ontology
ant auth login                                  # or ANTHROPIC_API_KEY: init asks Claude
export ONTOLOGY_SOURCE_DSN=postgresql://...   # the relational source, read only (or mysql://... for MariaDB)
export ONTOLOGY_DSN=postgresql://...          # where the graph lives: PostgreSQL with AGE, or without it
governed-ontology init --schema shop --graph shopgraph --llm-naming -o ontology.yaml   # draft from schema and grants
# edit ontology.yaml: set governance.approvers (and row ACLs) before proposing
governed-ontology ontology install                                                 # governance tables, once
governed-ontology ontology propose ontology.yaml                                   # review ...
ONTOLOGY_DSN=postgresql://reviewer@... \
governed-ontology ontology approve --graph shopgraph --version 1                   # ... by an approver role
governed-ontology apply --graph shopgraph                                          # labels + access policy
governed-ontology load  --graph shopgraph --as-of 2026-01-01                       # versioned rows
governed-ontology audit --graph shopgraph                                          # leak check per role
```

The five-minute walkthrough with a synthetic shop database is in the [guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes).

## Demos

**[workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/)** runs one Cypher query side by side under different roles, `as_of` and `known_at`, on a synthetic shop loaded four times. CI rebuilds it from `demos/shop/demo.sh` on a fresh PostgreSQL with AGE on every push to main.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=0#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="Four columns: sales_north, sales_south, finance and support each see a different part of the same shop graph" width="100%"></a></p>

More demos, each one Docker command on synthetic data: the shop on plain PostgreSQL, on Neo4j Enterprise and on Memgraph, and chunks that follow their document's access. **[All demos and how to run them](https://github.com/workdd/governed-ontology/tree/main/demos)**

## Compared with NVIDIA Auto Ontology

The full comparison, beyond relation discovery: purpose, access, history, approval, LLM use, where each is stronger and how to use both: **[docs/comparison-auto-ontology.md](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md)** ([on the site](https://workdd.github.io/governed-ontology/comparison-auto-ontology.html)).

Both tools find relations that a schema does not declare, so that is where we measured them: 70 public [BIRD](https://bird-bench.github.io/) databases (10 dev, 60 train) with their foreign keys removed and used as the answer key (637 column pairs), the same Claude model behind every LLM call.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg" alt="637 declared keys in 70 BIRD databases: governed-ontology found 418, Auto Ontology 303; LLM calls 70 against 2,770" width="100%"></p>

- Of the 637 declared keys, governed-ontology found 418 (66%) and Auto Ontology 303 (48%). Both found 249, governed-ontology alone 169, Auto Ontology alone 54, and both missed 165.
- Precision: 93% against 89% (31 and 37 wrong edges). Some wrong edges are real references that BIRD does not declare, such as `tags.wikipostid -> posts.id`.
- LLM calls: 70 against 2,770; 12 minutes against 152. Auto Ontology's calls also write terms, metrics and descriptions; governed-ontology writes those with `--llm-describe`, on by default since 0.6.0; this comparison ran without it.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg" alt="Recall per database: governed-ontology higher on 31, equal on 30, Auto Ontology higher on 9" width="100%"></p>

- Per database, governed-ontology found more of the keys in 31, Auto Ontology in 9, and they tied in 30.
- Where governed-ontology falls behind, the key points at a column that is not a primary or unique key (it links only to those), is composite, or is named after its own table, such as `c_nationkey -> n_nationkey`. Cases and every database: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md).

The same comparison as a graph, on codebase_community (every database: [bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)):

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg" alt="codebase_community table graph, each key coloured by which tool found it" width="100%"></p>

- Both tools found the keys into `users`. Auto Ontology missed four keys into `posts`, among them the self-reference `posts.parentid`; governed-ontology found all 13.
- Other arms, on the 10 dev databases: `--llm-propose` (one call per table, 68) finds one more key; adding the LLM judge (`--llm`) found the same keys with 367 more calls ([bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)).
- Measured after [#38](https://github.com/workdd/governed-ontology/issues/38), with no naming rule in the code. The dev results for Auto Ontology are the earlier run; the train databases ran with the same Auto Ontology commit. Read the recall as optimistic: BIRD's column names are cleaner than most legacy schemas. The naming step was designed after earlier runs on the 10 dev databases; the 60 train databases were not used before this run.

Method, caveats and the commands to reproduce: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md).

| | [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md) | governed-ontology |
| --- | --- | --- |
| Built for | Context for text-to-SQL agents: terms, mappings, metrics, lineage | A graph whose access and history PostgreSQL enforces |
| Relations | A model proposes foreign key candidates, kept when the data confirms them | The schema's naming conventions read by an LLM once, or an LLM that judges or proposes; every candidate must pass a value inclusion check |
| Access | MCP calls run with the signed-in user's permissions in the app | GRANT, row-level security and row ACLs on every label, checked per role by `audit` |
| Time | Not described in its README | Valid-time versions on every row; `as_of` reads any past instant |
| Terms and descriptions | Drafted by models from schemas, metadata and query history; certified by experts | Drafted from column comments and an LLM by `init`; approved with the spec; shown per role by the database |
| Change review | Experts certify terms in the UI or API | Spec versions proposed and approved by different database roles, enforced by triggers |
| Runs as | Web app, backend, ingestion and MCP services | One Python package against your database; a container image and a Helm chart for the REST API and scheduled loads |

Use Auto Ontology when agents must answer business questions over SQL. Use governed-ontology when a graph must show each user only what they may see, at the time they ask about.

## Access and versions at a glance

**Which rows a role sees.** Every reader's Cypher read passes the same checks in PostgreSQL, whatever the query shape.

```mermaid
flowchart TD
  q["A role runs Cypher: MATCH (n), MATCH (n:Label), ()-[e]->(), or a path"] --> g{"GRANT: is the role, or a role it belongs to, a reader of this label?"}
  g -- "no" --> deny1["Denied: permission error on a labeled match, row skipped on an unlabeled one"]
  g -- "yes" --> acl{"Row ACL: is the role a member of the row's role, region_{value}?"}
  acl -- "no, or the value is NULL and if_missing is deny" --> hide1["Row hidden"]
  acl -- "yes, or the value is NULL and if_missing is readers, or the label has no row ACL" --> vt{"Valid time: _valid_from ≤ as_of, and as_of < _valid_to unless _valid_to is missing (still current)?"}
  vt -- "no" --> hide2["Row hidden: it did not exist at that instant"]
  vt -- "yes" --> edge{"Is the row an edge?"}
  edge -- "no" --> ok["Row returned"]
  edge -- "yes" --> ends{"Are both endpoint vertices visible by the same rules?"}
  ends -- "no" --> hide3["Edge hidden, so a hidden vertex id does not leak"]
  ends -- "yes" --> ok
  q -. "variable-length path or graph stats" .-> vle{"Is the role in vle_roles of some graph?"}
  vle -- "no" --> deny2["Denied: EXECUTE revoked"]
  vle -- "yes" --> trusted["Runs: trusted to see the whole graph"]
  classDef pass fill:#e6f4ea,stroke:#34a853,color:#111
  classDef block fill:#fce8e6,stroke:#d93025,color:#111
  class ok,trusted pass
  class deny1,deny2,hide1,hide2,hide3 block
```

**How an ontology version moves.** Triggers enforce each step, so a client cannot skip one.

```mermaid
stateDiagram-v2
  [*] --> review: ontology propose (version must be newer)
  review --> review: approve by a role the policy in force names, not the proposer
  review --> certified: valid votes ≥ min_approvals (the stricter of old and new)
  review --> rejected_stale: a newer version was certified first
  certified --> superseded: a newer version is certified
  certified --> applied: apply, one transaction with apply_log, per-graph lock
  applied --> superseded: a newer version is certified
  superseded --> [*]
  rejected_stale --> [*]
  state "can no longer be approved" as rejected_stale
  state "certified and applied" as applied
```

Where permissions come from, how access is taken away, and the `as_of` timeline: [docs/security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md).

## Documentation

| | |
| --- | --- |
| [Guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | Walkthrough, the ontology spec, relation inference (`--llm-naming`, `--llm`, `--llm-propose`, `--vector` without an LLM), commands, dashboard, MCP |
| [Access control and versioning](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | Every Cypher path that plain RLS leaves open, how access is taken away, governance rules, architecture, limits |
| [Benchmark](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | How the BIRD comparison is run and scored |
| [Compared with NVIDIA Auto Ontology](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md) | Purpose, access, history, approval and LLM use side by side; where each is stronger; using both |
| [Design notes](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | In Korean |

## Development

```bash
uv sync
uv run pytest        # integration tests start apache/age:release_PG16_1.6.0 in Docker
uvx ruff check src tests
```

## License

Apache-2.0
