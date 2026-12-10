# governed-ontology

**English** | [한국어](https://github.com/workdd/governed-ontology/blob/main/README.ko.md) | [简体中文](https://github.com/workdd/governed-ontology/blob/main/README.zh-CN.md)

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)

**Build an ontology graph on [Apache AGE](https://age.apache.org/) from your relational database, and govern it:** who may see each node, what the graph looked like on any date, and who approved each change.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="The same Cypher query returns different rows for sales_north, is denied for support, and returns January's names with as_of" width="100%"></p>

**[Live demo](https://workdd.github.io/governed-ontology/)**: the access and time scenarios in the dashboard, built from a real PostgreSQL by CI.

**Status: alpha (0.1).** Tested on PostgreSQL 16 with AGE 1.6.0. Reader roles cannot reach hidden rows, edges or paths through any Cypher shape, nor learn a hidden value from an error. They can still see catalog metadata that PostgreSQL shows to every role: approximate row counts, label names, policy text and role names. Superusers, table owners and roles in `vle_roles` are trusted with the whole graph. The LLM options of `init` are experimental. Details: [threat model](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model). Found a way around it? See [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md).

**Scope.** A governed graph projection of relational data: tables and keys become labels and edges, and access, history and change approval come with them. It does not model business concepts, vocabularies or semantic constraints beyond that mapping; pair it with a semantic layer if you need one.

## Compared with NVIDIA Auto Ontology

Both tools find relations that a schema does not declare, so that is where we measured them: 70 public [BIRD](https://bird-bench.github.io/) databases (10 dev, 60 train) with their foreign keys removed and used as the answer key (637 column pairs), the same Claude model behind every LLM call.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg" alt="637 declared keys in 70 BIRD databases: governed-ontology found 418, Auto Ontology 303; LLM calls 70 against 2,770" width="100%"></p>

- Of the 637 declared keys, governed-ontology found 418 (66%) and Auto Ontology 303 (48%). Both found 249, governed-ontology alone 169, Auto Ontology alone 54, and both missed 165.
- Precision: 93% against 89% (31 and 37 wrong edges). Some wrong edges are real references that BIRD does not declare, such as `tags.wikipostid -> posts.id`.
- LLM calls: 70 against 2,770; 12 minutes against 152. Auto Ontology's calls also write terms, metrics and descriptions that governed-ontology does not make.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg" alt="Recall per database: governed-ontology higher on 31, equal on 30, Auto Ontology higher on 9" width="100%"></p>

- Per database, governed-ontology found more of the keys in 31, Auto Ontology in 9, and they tied in 30.
- Where governed-ontology falls behind, the key points at a column that is not a primary or unique key (it links only to those), is composite, or is named after its own table, such as `c_nationkey -> n_nationkey`. Cases and every database: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md).

The same comparison as a graph, on codebase_community (every database: [bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)):

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg" alt="codebase_community table graph, each key coloured by which tool found it" width="100%"></p>

- Both tools found the keys into `users`. Auto Ontology missed four keys into `posts`, among them the self-reference `posts.parentid`; governed-ontology found all 13.
- Other arms, on the 10 dev databases: `--llm-propose` (one call per table, 68) finds one more key; adding the LLM judge (`--llm`) found the same keys with 367 more calls ([bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)).
- The dev results for Auto Ontology are the earlier run; the train databases ran with the same Auto Ontology commit.

Method, caveats and the commands to reproduce: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md).

| | [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md) | governed-ontology |
| --- | --- | --- |
| Built for | Context for text-to-SQL agents: terms, mappings, metrics, lineage | A graph whose access and history PostgreSQL enforces |
| Relations | A model proposes foreign key candidates, kept when the data confirms them | The schema's naming conventions read by an LLM once, or an LLM that judges or proposes; every candidate must pass a value inclusion check |
| Access | MCP calls run with the signed-in user's permissions in the app | GRANT, row-level security and row ACLs on every label, checked per role by `audit` |
| Time | Not described in its README | Valid-time versions on every row; `as_of` reads any past instant |
| Change review | Experts certify terms in the UI or API | Spec versions proposed and approved by different database roles, enforced by triggers |
| Runs as | Web app, backend, ingestion and MCP services | One Python package against your database |

Use Auto Ontology when agents must answer business questions over SQL. Use governed-ontology when a graph must show each user only what they may see, at the time they ask about.

## What it does

| | |
| --- | --- |
| **Ontology from the source** | Tables become vertex labels, foreign keys become edge labels, and the source's `SELECT` grants become each label's readers. |
| **Relations nobody declared** | Columns that reference another table without a foreign key are found by the schema's own naming conventions, which Claude reads once or you write, and confirmed against the data; Claude can judge the ones whose names say nothing. Each inferred edge carries its evidence into review. |
| **Access that holds on every Cypher path** | Generated row-level security covers labeled and unlabeled matches, edges and their endpoints, and denies the AGE functions that ignore RLS. A source column can decide which role sees each row. |
| **Any point in time** | Each load keeps changed vertices and edges as new versions. One setting, `governed_ontology.as_of`, turns every query into a query on the past. |
| **Approved ontology changes** | New ontology versions are proposed, approved by someone else and certified before they can be applied. PostgreSQL enforces this, not the client. |
| **Leak audit** | `audit` queries the graph as each role and compares the result with what the approved spec allows, and reports grants the spec does not list. |

## Quick start

```bash
pip install 'governed-ontology[llm]'          # "[mcp]" too for the MCP server
ant auth login                                  # or ANTHROPIC_API_KEY: --llm-naming asks Claude
export ONTOLOGY_SOURCE_DSN=postgresql://...   # the relational source, read only
export ONTOLOGY_DSN=postgresql://...          # PostgreSQL with AGE, where the graph lives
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

## See it in the dashboard

**Live demo: [workdd.github.io/governed-ontology](https://workdd.github.io/governed-ontology/)**, a static copy that CI rebuilds from `examples/shop/demo.sh` on a fresh PostgreSQL with AGE. Every answer on it came from the database; roles and times are fixed per scenario. Run the script yourself to change them.

The demo loads the synthetic shop four times, one change each month:

| Load | Change in the source |
| --- | --- |
| 2026-01-01 | first load |
| 2026-02-01 | customer Cyd moves from north to south; Ada places order 103 |
| 2026-03-01 | Brook's order 101 is cancelled: it and its payment are deleted |
| 2026-04-01 | Ada is renamed "Ada L." |

Each scenario runs one query side by side; each column draws what that role, at that time, can see, and faded nodes are what it cannot. Click a picture to open it live.

**Access.** sales_north and sales_south see the customers of their own region; Orders has no row ACL, so both see every order, but only the edges to customers they may see. finance is granted Orders and Customers, but its row ACL hides every customer and the edges to them. support has no grant on Orders and is denied.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=0#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="Four columns: sales_north sees Ada L., sales_south sees Cyd, finance sees orders but no customers, support is denied Orders" width="100%"></a></p>

**Valid time (`as_of`): a customer changes region.** In January Cyd is in sales_north's view; from February in sales_south's. The row ACL is checked against the version of that time.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=1#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-valid-time.png" alt="Four columns: sales_north and sales_south in January and February, Cyd moves from the north to the south column" width="100%"></a></p>

**Valid time: one role, four months.** sales_south's orders in the middle of each month: Brook's order 101 in January, Cyd's order 102 joins in February, order 101 is gone from March.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=2#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-timeline.png" alt="Four columns, January to April, for sales_south: order 101 and then 102, then only 102" width="100%"></a></p>

**Valid time: a deleted row stays in the past.** Deleting order 101 and its payment from the source closes their versions instead of erasing them: as of February finance still sees both, as of March they are gone.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=3#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-deleted.png" alt="Two columns for finance: in February payments 1000 and 1001 point to orders 100 and 101; in March only 1000 and 100 remain" width="100%"></a></p>

**Valid time: a property changes.** The April load writes a new version of the same customer: as of March the old name answers, as of April the new one.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=4#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-renamed.png" alt="Two columns for sales_north: Ada in March, Ada L. in April, with the same orders" width="100%"></a></p>

**Transaction time (`known_at`).** The same question, sales_north's orders now, as the graph stood before the February load, before the April load, and now. Each column reproduces what a report run at that moment showed.

<p align="center"><a href="https://workdd.github.io/governed-ontology/?scenario=5#scenarios"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-known-at.png" alt="Three columns: before February sales_north sees Ada and Cyd's order 102; before April Ada's orders 100 and 103; now the same orders under Ada L." width="100%"></a></p>

The dashboard, its scenario file, the ontology diagram and the static export: [guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#dashboard).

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
| [Guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | Walkthrough, the ontology spec, relation inference (`--llm-naming`, `--llm`, `--llm-propose`), commands, dashboard, MCP |
| [Access control and versioning](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | Every Cypher path that plain RLS leaves open, how access is taken away, governance rules, architecture, limits |
| [Benchmark](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | How the BIRD comparison is run and scored |
| [Design notes](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | In Korean |

## Development

```bash
uv sync
uv run pytest        # integration tests start apache/age:release_PG16_1.6.0 in Docker
```

## License

Apache-2.0
