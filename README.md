# governed-ontology

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)

**Build an ontology graph on [Apache AGE](https://age.apache.org/) from your relational database, and govern it.**
Who may see each node, what the graph looked like on any date, and who approved each change to the ontology.

```sql
SET ROLE sales_north;                          -- sees northern customers only
SET governed_ontology.as_of = '2026-01-15';    -- as they were in January
SELECT * FROM cypher('shopgraph', $$
  MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name
$$) AS (name agtype);
```

Same graph, same query: each role sees only the rows it is allowed to see, at the instant it asks for.

**Scope.** governed-ontology is a governed graph projection of relational data: tables and keys become labels and edges, and access, history and change approval come with them. It does not model business concepts, vocabularies or semantic constraints beyond that mapping; pair it with a semantic layer if you need one.

## What it does

| | |
| --- | --- |
| **Ontology from the source** | Tables become vertex labels, foreign keys become edge labels, and the source's `SELECT` grants become each label's readers. |
| **Relations nobody declared** | Columns that reference another table without a foreign key are found by name and confirmed against the data; Claude can judge the ones whose names say nothing. Each inferred edge carries its evidence into review. |
| **Access that holds on every Cypher path** | Generated row-level security covers labeled and unlabeled matches, edges and their endpoints, and denies the AGE functions that ignore RLS. A source column can decide which role sees each row. |
| **Any point in time** | Each load keeps changed vertices and edges as new versions. One setting, `governed_ontology.as_of`, turns every query into a query on the past. |
| **Approved ontology changes** | New ontology versions are proposed, approved by someone else and certified before they can be applied. PostgreSQL enforces this, not the client. |
| **Leak audit** | `audit` queries the graph as each role and compares the result with what the approved spec allows, and reports grants the spec does not list. |

```mermaid
flowchart LR
  SRC[("Source DB<br/>tables, keys, grants")] -->|init| SPEC["ontology.yaml<br/>labels, readers, row ACL"]
  SPEC -->|propose| REV{"approve<br/>by another role"}
  REV -->|certified| APPLY["apply<br/>labels + access policy"]
  SRC -->|"load --as-of"| GRAPH[("AGE graph<br/>versioned vertices and edges")]
  APPLY --> GRAPH
  GRAPH -->|"SET ROLE / as_of"| Q["Cypher queries"]
  GRAPH -->|audit| REP["leak report per role"]
```

## Compared with NVIDIA Auto Ontology

[NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md) and this project both start from a relational schema and both call the result an ontology, but they answer different questions. Auto Ontology gives an agent the business meaning it needs to write correct SQL. governed-ontology controls who can see which part of a graph, and as of when.

| | NVIDIA Auto Ontology | governed-ontology |
| --- | --- | --- |
| Goal | Context for text-to-SQL agents: terms, mappings, metrics, lineage ([README](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md#how-it-works)) | An Apache AGE graph whose access and history are enforced by PostgreSQL |
| Output | Ontology in Postgres with embeddings in pgvector; Ossie YAML import and export | Vertex and edge labels in an AGE graph, plus a versioned spec |
| Relations | A model proposes foreign key candidates; inferred links are kept when the data confirms them | Declared foreign keys, plus inferred ones: name rules, an optional LLM that judges name-less candidates or proposes relations (`--llm-propose`, also to unique and composite keys); every candidate must pass a value inclusion check |
| Review | Experts certify terms and attributes in the UI or API | Spec versions are proposed and approved by different database roles; triggers enforce it |
| Access | MCP calls run with the signed-in user's permissions in the app ([MCP server](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md#mcp-server)) | GRANT, row-level security and row ACLs on every label; edges need both endpoints visible; checked per role by `audit` |
| Time | Not described in its README | Valid-time versions on every row; `as_of` reads the graph at any past instant |
| Interfaces | Web UI, REST API, MCP, CLI | CLI, MCP and a read-only local dashboard |
| Runs as | Several services (web app, backend, ingestion, MCP server) | One Python package against your database |

Use Auto Ontology when agents must answer business questions over SQL databases. Use governed-ontology when a graph must show each user only what they may see, at the time they ask about. They do not depend on each other.

## Try it in five minutes

```bash
pip install git+https://github.com/workdd/governed-ontology

docker run -d --name age -e POSTGRES_PASSWORD=secret -p 5432:5432 apache/age:release_PG16_1.6.0
export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
export ONTOLOGY_SOURCE_DSN=$ONTOLOGY_DSN

# a small synthetic shop: customers, products, orders, payments, and team/region roles
psql "$ONTOLOGY_DSN" -c 'CREATE EXTENSION IF NOT EXISTS age' -f examples/shop/source.sql
psql "$ONTOLOGY_DSN" -c 'CREATE ROLE reviewer IN ROLE ontology_owner' \
                     -c 'CREATE ROLE sales_north IN ROLE sales, region_north'
```

**1. Draft the ontology** from the source schema and its grants, including relations that have no foreign key:

```bash
governed-ontology init --schema shop --graph shopgraph --infer -o ontology.yaml
```

```
infer: reviews.product_id -> products.id [name_rule, inclusion 100% of 2] accepted
infer: reviews.written_by -> customers.id [value_only, inclusion 100% of 3] rejected (needs a judge (--llm))
infer: reviews.written_by -> reviews.id [value_only, inclusion 100% of 3] rejected (needs a judge (--llm))
infer: 1 relation(s) added: REVIEWS_PRODUCT
```

The draft has every label and reader. Add what only you know, such as the row ACL and the approvers. `examples/shop/ontology.yaml` is the finished version used below.

**2. Review, approve, apply.** The approver must be a different role from the proposer:

```bash
governed-ontology ontology install
governed-ontology ontology propose examples/shop/ontology.yaml
governed-ontology ontology approve --graph shopgraph --version 1 \
  --dsn "$ONTOLOGY_DSN?options=-c%20role%3Dreviewer"
governed-ontology apply --graph shopgraph
```

**3. Load, change the source, load again:**

```bash
governed-ontology load --graph shopgraph --as-of 2026-01-01
psql "$ONTOLOGY_DSN" -c "UPDATE shop.customers SET name = 'Ada L.' WHERE id = 1"
governed-ontology load --graph shopgraph --as-of 2026-02-01
```

```
created         Customers=1, ORDERS_CUSTOMER=1
closed          Customers=1, ORDERS_CUSTOMER=1
unchanged       Customers=2, ORDERS_CUSTOMER=2, ORDERS_PRODUCT=3, Orders=3, PAYMENTS_ORDER=2, ...
```

Only the renamed customer and the edge pointing at it got new versions.

**4. Query as a role, at a time,** with the SQL at the top of this page. `sales_north` gets `Ada` and `Cyd` in January and `Ada L.` and `Cyd` after February 1. `sales` alone gets no customers, because it is in no region role.

**5. Check for leaks.** Without `--role`, every reader in the spec is probed:

```bash
governed-ontology audit --graph shopgraph --role sales_north --role support
```

```
sales_north      label:Orders         ok
sales_north      label:Payments       denied (permission denied for table Payments)
sales_north      label:Customers      ok
sales_north      any_vertex           ok
sales_north      any_edge             ok
sales_north      var_length           denied (permission denied for function age_vle)
support          label:Orders         denied (permission denied for table Orders)
...
0 leaking probe(s) out of 16
```

## The ontology spec

```yaml
graph: shopgraph
version: 1
source: {schema: shop}
governance: {approvers: [ontology_owner], min_approvals: 1}
policy: {vle_roles: [graph_admin]}        # may run variable-length paths and graph stats
labels:
  Customers:
    kind: vertex
    source: {table: customers, key: [id]}
    properties: [id, name, region, email]
    readers: [finance, sales, support]    # from the source table's SELECT grants
    row_acl: {column: region, role: "region_{value}"}   # row visible to members of region_<region>
                                                        # a NULL region hides the row; add if_missing: readers to show it to every reader
  ORDERS_CUSTOMER:
    kind: edge
    source: {table: orders, from: Orders, to: Customers, from_columns: [id], to_columns: [customer_id]}
    readers: [finance, sales]
```

`init` fills in everything except `row_acl`, `governance` and `policy`. It skips tables without a primary key and foreign keys that do not reference a primary key, and it warns about roles that can read only some columns: RLS hides rows, not properties, so such columns belong in a label of their own.

## Inferring relations

`init --infer` looks for columns that reference another table without a declared foreign key. Three modes, from cheapest to broadest:

| Mode | Candidates come from | LLM calls |
| --- | --- | --- |
| `--infer` | Name rules | None |
| `--infer --llm` | Name rules, and values contained in a key; the LLM judges the name-less ones | One per name-less candidate that passes the data check |
| `--llm-propose` | Name rules, and relations the LLM proposes after reading the schema, to primary, unique or composite keys | One per table |

Every candidate, whatever its source, is checked against the data and kept only when at least `--threshold` of its distinct values exist in the target key.

| Candidate | Found by | Accepted when |
| --- | --- | --- |
| `name_rule` | The column is named after the table: `product_id`, `productid`, `product`, `product_ref`, `product_no`, `product_code` for `products` | At least `--threshold` (default 95%) of its distinct values exist in the key |
| `value_only` | Same type category and values contained in the key, name unrelated | As above, at least `--min-distinct` (default 3) distinct values, **and** a judge says the columns mean the same thing |
| `llm_proposed` | The LLM reads the table and a catalog of all tables (names, types, keys, comments) | As above, and the proposal's confidence is at least 0.5. The target must be a primary or unique key |

### Schemas that ignore naming conventions

Name rules find `product_id -> products.id`. They do not find `tb_cmp_vm.prj_id -> tb_cmp_project.project_id`, `owner_no -> tb_user.emp_no` (a unique business key) or `(status_grp, status_cd) -> tb_code(grp_cd, cd)` (a composite code table). `--llm-propose` asks the LLM for exactly these, then the data decides:

```bash
governed-ontology init --schema legacy --graph legacygraph --llm-propose -o ontology.yaml
```

A proposal is rejected when its table or columns do not exist, when the target is not a key, when the types cannot match, or when the values do not fit. An edge to a unique key other than the primary key carries `to_key`, and `load` resolves it through that key:

```yaml
  TB_CMP_VM_OWNER_NO:
    kind: edge
    source: {table: tb_cmp_vm, from: TbCmpVm, to: TbUser, from_columns: [vm_id], to_columns: [owner_no], to_key: [emp_no]}
```

The LLM gets schema information only, unless `--llm-samples` is given: then up to five values per column of the table being mapped are sent too.

Containment alone is weak evidence: small integers such as counts or ratings fit many id ranges. In the example, `reviews.written_by` fits both `customers.id` and `reviews.id`. With `--llm`, Claude reads the table and column names, types and comments and decides which, if either, is a reference:

```bash
pip install 'governed-ontology[llm]'
ant auth login        # or set ANTHROPIC_API_KEY
governed-ontology init --schema shop --graph shopgraph --infer --llm -o ontology.yaml
```

By default no row values are sent: the judge gets the schema (names, types, comments) and two counts measured from the data, how many distinct values were checked and how many of them exist in the target key. Add `--llm-samples` to also send up to five example values per candidate. A refusal, an API error or an unreadable answer never accepts a candidate.

Each accepted relation is an edge label with its evidence (values below are illustrative):

```yaml
  REVIEWS_WRITTEN_BY:
    kind: edge
    source: {table: reviews, from: Reviews, to: Customers, from_columns: [id], to_columns: [written_by]}
    readers: [sales, support]
    inferred: {method: value_only, inclusion: 1.0, values_checked: 3, judge: "claude:claude-opus-5-5",
               confidence: 0.9, reason: "..."}
```

`diff` and `ontology propose` mark these `[INFERRED]`, so the approver sees which edges come from evidence rather than from the schema.

## Commands

| Command | What it does |
| --- | --- |
| `init` | Draft a spec from a source schema. `--infer` adds relations without foreign keys, `--llm` lets Claude judge name-less ones |
| `grants SPEC` | Compare a spec's readers with the source grants. Exit code 1 on drift |
| `diff OLD NEW` | Changes between two specs. Added readers, dropped row ACLs and new trusted roles are flagged `[ACCESS WIDENED]` |
| `policy render SPEC` | Print the access SQL without applying it |
| `ontology install`, `propose`, `approve`, `status` | Versioned, approved ontology changes |
| `apply` | Create labels and apply the policy of the newest certified version |
| `load` | Load the source as a new point-in-time version |
| `audit` | Run labeled, unlabeled, edge and variable-length probes as each role against what the approved spec allows, and list grants the spec does not. Rows whose ACL column is not kept as a property are reported as unverifiable. Exit code 2 on a leak or a drift |
| `snapshot` | Copy the graph as of one instant into a new graph with the same policy |
| `mcp` | Serve the graph to MCP clients over stdio, as the DSN's own role |
| `dashboard` | Read-only web page on 127.0.0.1: what each role sees, audit, versions, load history, queries |

Every command takes `--dsn` (or `ONTOLOGY_DSN`); `init`, `grants` and `load` also take `--source` (or `ONTOLOGY_SOURCE_DSN`).

## Dashboard

```bash
governed-ontology dashboard --dsn "$ONTOLOGY_DSN" --graph shopgraph   # http://127.0.0.1:8765
```

One page, read-only, served on the loopback interface only. Every number is queried as a database role.

| Section | Shows |
| --- | --- |
| Overview | Applied version, last load, and per label the rows the selected role can see at the selected time |
| Access matrix | Roles by labels, with visible row counts; **Run audit** adds leak and over-block results per role |
| Versions | Status, proposer and approvers of each version, and the changes between two of them |
| Time | Each load and how many vertices the selected role could see as of it |
| Query | Read-only Cypher as the selected role and time |

**View as** switches role with `SET LOCAL ROLE`, which PostgreSQL allows only for roles the login belongs to. A login that is a superuser or has `BYPASSRLS` gets a warning, because it sees every row regardless of policy. The audit needs a login that can read all label tables. API calls need a header the page sets and a loopback `Host`, so other sites open in the browser cannot read the dashboard.

## Use it from an agent (MCP)

`governed-ontology mcp` lets Claude Code, Claude Desktop, Cursor or any MCP client read the graph. It logs in with the DSN you give it and never changes role, so the agent sees exactly what that database user sees: ungranted labels raise a permission error, row ACLs and edges with a hidden endpoint are filtered, and `as_of` reads the past.

```bash
pip install "governed-ontology[mcp] @ git+https://github.com/workdd/governed-ontology"

# Claude Code
claude mcp add shopgraph -e ONTOLOGY_DSN="postgresql://nina:secret@localhost:5432/app" \
  -- governed-ontology mcp --graph shopgraph
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "shopgraph": {
      "command": "governed-ontology",
      "args": ["mcp", "--graph", "shopgraph"],
      "env": { "ONTOLOGY_DSN": "postgresql://nina:secret@localhost:5432/app" }
    }
  }
}
```

| Tool | What it does |
| --- | --- |
| `whoami` | The login role, the roles it belongs to, and the graph |
| `labels` | Labels this role can read, with properties, edge endpoints and row ACL column |
| `query` | Read-only Cypher. `columns` names the RETURN items, `as_of` takes an ISO date, `max_rows` caps the result (up to 1000) |
| `versions` | Ontology versions with status, proposer, approvers and apply time |
| `spec` | A spec version as YAML, the applied one by default |
| `diff` | Changes between two spec versions, with `[ACCESS WIDENED]` flags |
| `propose` | Submit a spec for review. Only with `--allow-propose` |

- Give the agent its own login role, as you would a person. A superuser DSN would let it see everything.
- Write clauses are refused, and each query runs in a read-only transaction as a second check.
- There is no `approve` or `apply` tool. An agent can at most propose; a person in an approver role decides.

## Access and versions at a glance

**Which rows a role sees.** Every reader's Cypher read passes the same checks in PostgreSQL, whatever the query shape. Green is returned, red is denied or hidden. Two exceptions by design: the label tables' owner bypasses RLS, and roles in `vle_roles` run paths that cross hidden vertices.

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

**Where permissions come from.** Source grants become each label's readers in the spec. Applying an approved spec turns the readers into grants and policies, and takes away whatever the spec no longer lists. `audit` checks the graph against the spec.

```mermaid
flowchart LR
  subgraph src["Source database"]
    t1["customers: SELECT to sales, support, finance"]
    t2["payments: SELECT to finance"]
  end
  subgraph spec["Approved spec: ontology.yaml"]
    l1["Customers: readers sales, support, finance; row_acl region → region_{value}"]
    l2["Payments: readers finance"]
    v["vle_roles: graph_admin"]
  end
  subgraph db["AGE graph, enforced by PostgreSQL"]
    g1["GRANT SELECT on each label to its readers; everyone else revoked"]
    r1["RLS on each label and on the parent tables: row ACL, valid time, edge endpoints"]
    x1["EXECUTE on age_vle and stats: graph_admin, plus roles other graphs trust (database-wide)"]
    rt["Labels missing from the spec: retired, USING (false)"]
  end
  t1 -- "init copies grants as readers" --> l1
  t2 -- "init" --> l2
  l1 -- "apply" --> g1
  l2 -- "apply" --> g1
  l1 -- "apply" --> r1
  v -- "apply" --> x1
  spec -- "apply" --> rt
  db -- "audit compares visible rows and grants with the spec" --> spec
```

**How an ontology version moves.** PostgreSQL triggers enforce each step, so a client cannot skip one.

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

**What `as_of` reads.** A load never overwrites a row: it closes the old version and opens a new one. The timeline below is the quick start's customer 1, loaded on January 1 and again on February 1 after a rename.

```mermaid
gantt
  title Customer 1 in the graph, by valid time
  dateFormat YYYY-MM-DD
  axisFormat %b %d
  section name
  "Ada" (load at Jan 01, closed at Feb 01)      :done, a1, 2026-01-01, 2026-02-01
  "Ada L." (load at Feb 01, still open)          :active, a2, 2026-02-01, 2026-03-01
  section queries
  as_of = Jan 15 sees "Ada"                     :milestone, m1, 2026-01-15, 0d
  no as_of (now) sees "Ada L."                  :milestone, m2, 2026-02-20, 0d
```

## Why the access policy is generated

Plain RLS on AGE label tables leaves several Cypher paths open. Measured on PostgreSQL 16 with AGE 1.6.0:

| Cypher | RLS on label tables | + parent-table and edge-endpoint policies | + EXECUTE revoked on global-graph functions |
| --- | --- | --- | --- |
| `MATCH (n:Label)` | blocked | blocked | blocked |
| `MATCH (n)` | **leaks** | blocked | blocked |
| `MATCH ()-[e]->()` | **leaks** | blocked | blocked |
| `MATCH ()-[*2]->()` | **leaks** | **leaks**, walks through hidden vertices | denied |
| `vertex_stats(n)`, `age_graph_stats` | **leaks** | **leaks** | denied |

`MATCH (n)` reads the parent table `_ag_label_vertex`, where only the parent's policy applies. Variable-length paths and graph stats read AGE's global graph cache, which ignores RLS. governed-ontology generates policies for all of these, and `audit` checks the result.

## How it works

```mermaid
flowchart LR
  subgraph clients["Clients"]
    direction TB
    op["Operator: governed-ontology CLI (init, propose, apply, load, audit)"]
    appr["Approvers: ontology approve, as a different role than the proposer"]
    rd["Readers: Cypher as their own role, optional governed_ontology.as_of"]
  end
  src[("Source PostgreSQL: tables, keys, grants, comments (read only)")]
  llm["Claude API (optional): judge for value-only relation candidates"]
  subgraph target["Target PostgreSQL 16 + Apache AGE"]
    direction TB
    gov[("governed_ontology schema: spec versions, approvals, load log")]
    trg["Triggers: proposer and approver from current_user, no self-approval, certify at min_approvals"]
    hlp["Helper functions: row ACL via pg_has_role, valid-time filter, pinned search_path"]
    ag[("AGE graph: label tables with GRANT + RLS, _valid_from / _valid_to on every row")]
  end
  op -- "init: read schema and grants" --> src
  op -. "init --llm: schema, two counts, samples only with --llm-samples" .-> llm
  op -- "propose" --> gov
  appr -- "approve" --> gov
  gov --- trg
  op -- "apply newest certified version" --> ag
  op -- "load --as-of: rows from source" --> ag
  ag --- hlp
  rd -- "MATCH, edges, paths" --> ag
  op -- "audit: probe as each role" --> ag
```

```mermaid
flowchart TD
  subgraph draft["Draft: init"]
    direction LR
    d1["SQL: read tables, keys, declared foreign keys, grants, comments"] --> d2["Rules: vertex label per table, edge label per foreign key, readers from grants"]
    d2 --> d3["Rules + SQL: relation candidates by name and value inclusion"]
    d3 --> d4["LLM: judge value-only candidates"]
  end
  subgraph govern["Governance: propose and approve"]
    direction LR
    g1["Diff against the applied version: ACCESS WIDENED, INFERRED"] --> g2["Trigger: record proposer, reject self-approval"] --> g3["Trigger: certify at min_approvals"]
  end
  subgraph access["Access: apply"]
    direction LR
    a1["SQL: GRANT per label to its readers"] --> a2["SQL: RLS per label, row ACL and valid-time filter"] --> a3["SQL: parent-table policies, edge needs both endpoints"] --> a4["SQL: revoke global-graph functions (VLE, stats) except vle_roles"]
  end
  subgraph tload["Time: load"]
    direction LR
    t1["SQL: read current source rows, stamped valid from T (later than the last load)"] --> t2["Close changed or removed versions at T"] --> t3["Open new versions from T, re-point edges"]
  end
  subgraph check["Check: audit and snapshot"]
    direction LR
    c1["Compute expected visibility from source"] --> c2["Probe Cypher as each role: label, any vertex, any edge, paths"] --> c3["Leak report"]
    c4["Snapshot graph as of T"]
  end
  draft --> govern --> access --> tload --> check
  classDef model fill:#e8f0fe,stroke:#3b6fd4,color:#111
  classDef det fill:#f2f2f2,stroke:#777,color:#111
  classDef guard fill:#fdecea,stroke:#c0392b,color:#111
  classDef optional stroke-dasharray:5 5
  class d4 model
  class d1,d2,d3,g1,t1,t2,t3,c1,c3,c4 det
  class g2,g3,a1,a2,a3,a4,c2 guard
  class d4 optional
```

Blue: model call. Gray: deterministic (SQL or rules). Red: enforced in the database, so it holds for every client. Dashed: optional.

- **Source PostgreSQL** is only read: by `init` for the draft and by `load` for rows.
- **The CLI** holds no state of its own; specs, versions and load history live in the target database.
- **Approval rules** are triggers in the target database, so they hold for any client, not just this CLI.
- **Readers** connect as their own role. What they see is decided by grants, RLS and `pg_has_role`, not by an application.
- **Claude** is called only by `init --llm`, only for value-only candidates, and gets row values only with `--llm-samples`.

**Access.** Each label table gets `GRANT SELECT` for its readers and an RLS policy. The parent tables get a policy that re-checks the child table's privilege through `tableoid`. An edge is visible only when both endpoints are. A row ACL is stored as an `_acl` property and checked with `pg_has_role`; if the role does not exist, nobody but the owner sees the row. Helper functions pin `search_path`, so a user cannot shadow `pg_has_role` from a schema of their own. Readers get no write privileges.

**Time.** Every vertex and edge carries `_key`, `_valid_from` and `_valid_to`. A load at time T closes changed or removed versions at T, creates new ones from T, and moves edges whose endpoint got a new version. At any instant there is one version per key, and edges connect versions valid at that instant. Loads must move forward in time. `governed_ontology.as_of` defaults to now.

**Governance.** Versions live in `governed_ontology.ontology_version`. Triggers record the proposer and approver as `current_user`, require each new version to be larger, reject self-approval, and certify a version once it has `min_approvals`. Approvers and `min_approvals` come from the policy in force, the certified version, so a proposal cannot name its own approvers or lower the bar; only before a graph's first certification is a version approved under its own policy. A proposal older than the certified version can no longer be approved, and votes are counted again at certification: a vote from someone the policy in force no longer names does not count. Clients cannot update the table. `apply` takes only the newest certified version, once, and applies it and records it in one transaction under a per-graph lock.

**Taking access away.** Applying a spec also removes what the spec no longer grants. Readers dropped from a label lose `SELECT`. A label dropped from the spec is retired: every grant is revoked, PUBLIC included, and its policy becomes `USING (false)`; the next `load` ends its open rows, and the history stays for the owner. A role dropped from `vle_roles` loses `EXECUTE` on the variable-length path and stats functions, as does any role granted it by hand: the functions are database-wide, so the roles every graph trusts are tracked in `governed_ontology.vle_grant` (filled from the applied specs of other graphs, and forgetting graphs that were dropped) and everyone else is revoked. A row whose ACL column is NULL is hidden unless the label says `if_missing: readers`.

**Audit.** The expected visible set is computed in Python from the raw tables, separately from the SQL policies, and compared with what each role gets back from Cypher.

## Limits

- Superusers and table owners bypass RLS, so they also ignore `as_of`. Load as the owner, query as reader roles.
- Revoking `age_vle`, `age_vertex_stats` and `age_graph_stats` applies to the whole database. Roles in `vle_roles` walk through vertices they cannot see; only the end vertex is filtered. Grant it to roles that may see the whole graph, or run path queries on a `snapshot`.
- `as_of` is a view filter, not a security boundary: anyone can set it.
- `MATCH (n:Label)` on a label the role has no grant for raises a permission error instead of returning nothing.
- Property-level hiding is not supported.
- The edge policy looks up both endpoints. On large graphs, index `id`, `start_id` and `end_id`.
- Only valid time is queryable. `_loaded_at` keeps load time for a later transaction-time axis.
- Tested on PostgreSQL 16 with AGE 1.6.0.

## Development

```bash
uv sync
uv run pytest        # integration tests start apache/age:release_PG16_1.6.0 in Docker
```

Design notes, in Korean: [docs/design.md](docs/design.md).

## License

Apache-2.0
