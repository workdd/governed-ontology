# Access control and versioning

How governed-ontology enforces access, takes it away, and versions the ontology. Back to the [README](../README.md).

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
  vt -- "yes" --> then{"A past row: do both the access of that instant and today's allow it (label readers and row ACL)?"}
  then -- "no" --> hide4["Row hidden: access was given later, or taken away since"]
  then -- "yes, or the row is current" --> edge{"Is the row an edge?"}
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
  class deny1,deny2,hide1,hide2,hide3,hide4 block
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

`MATCH (n)` reads the parent table `_ag_label_vertex`, where only the parent's policy applies. `MATCH ()-[e]->()` reads the parent edge table, and an edge whose endpoint is hidden still returns that vertex's id. Variable-length paths and graph stats read AGE's global graph cache, which ignores RLS. governed-ontology generates policies for all of these, and `audit` checks the result: it queries the graph as each reader in the approved spec (`--role` adds others) and compares what it sees with what the spec allows.

Upstream status: AGE master applies RLS and `SELECT` privileges to the global graph since [apache/age#2561](https://github.com/apache/age/pull/2561) (setting `age.enforce_rls_in_traversal`, on by default). No release includes it yet: 1.8.0 and earlier read the cache without RLS. Once a release ships it, revoking the path and stats functions may no longer be needed on that version; governed-ontology has not been tested against it. The parent-table case is known upstream too: AGE's own `rls_vle` regression test notes that an untyped `MATCH` scans the parent table, which the label table's policy does not filter.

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
  llm["Claude API: descriptions and relation candidates, from init only"]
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
- **`quickstart`** keeps those rules but satisfies them for you: it proposes as your login and approves version 1 as `GRAPH_approver`, a role it creates and grants to you. One person thus certifies the first version. It is meant for trying the tool on your own data; for a graph others rely on, name real reviewers in `governance.approvers` before the next version.
- **Readers** connect as their own role. What they see is decided by grants, RLS and `pg_has_role`, not by an application.
- **Shared MCP server** (`mcp --http`): each bearer token maps to one role, and every tool call runs on a new connection after `SET ROLE` to it. The login must be `NOINHERIT`, not a superuser and not `BYPASSRLS`, and its roles must be reader roles. A caller's Cypher or SQL runs inside a temporary function owned by the caller's role, where PostgreSQL itself refuses any change of role until the query ends; so each role needs `TEMPORARY` on the database, and the server needs the primary, not a read-only replica. Statements containing `set_config` or `U&` escapes, and functions that answer for a role given by name, are refused before that as well. Tokens are 256-bit random values stored only as SHA-256 hashes. Whoever holds a token reads as its role, so send it over TLS.
- **`simulate`** shows every previewed role's row counts, so it runs only for a member of the graph's approver roles or a superuser. Its throwaway graphs live inside one transaction that is always rolled back.
- **Source revocations** reach the graph at the next `load`: a reader that lost `SELECT` on a label's source table loses `SELECT` on the label before any row is written. Between a revocation in the source and the next load, the reader still reads the graph, so schedule loads as often as revocations must take effect. Grants added in the source are never copied; they need an approved version.
- **A model** (Claude, or the OpenAI-compatible endpoint you set) is called only by `init` and `quickstart`, and only when one is configured: for descriptions and terms by default (one call per 30 tables and one for terms; `--no-llm-describe` turns it off), and by `--llm-naming`, `--llm` (once per value-only candidate) and `--llm-propose` (once per table, with the schema of every table). It gets names, types, comments and counts; row values only with `--llm-samples`.
- **Descriptions from an agent** (`propose_descriptions`, `propose_meaning` in the database) become a version in review and change nothing else. The merge runs inside the database, because a reader may not read the spec: only labels the role reads, only empty slots, no text that names another label. The proposer is recorded as that role, which cannot approve the version and cannot read it.

**Access.** Each label table gets `GRANT SELECT` for its readers and an RLS policy. The parent tables get a policy that re-checks the child table's privilege through `tableoid`. An edge is visible only when both endpoints are. A row ACL is stored as an `_acl` property and checked with `pg_has_role`; if the role does not exist, nobody but the owner sees the row. Helper functions pin `search_path`, so a user cannot shadow `pg_has_role` from a schema of their own. Readers get no write privileges.

**Time.** Every vertex and edge carries `_key`, `_valid_from` and `_valid_to`. A load at time T closes changed or removed versions at T, creates new ones from T, and moves edges whose endpoint got a new version. At any instant there is one version per key, and edges connect versions valid at that instant. Loads must move forward in time. `governed_ontology.as_of` defaults to now. Each load also stamps `_loaded_at` and `_closed_at` with its wall-clock time, so `governed_ontology.known_at` shows the graph as it stood at a past moment, before later loads changed it; `as_of` then defaults to `known_at`.

**Access to the past.** A past row needs the access of then and of now. Now: the grants above, and the `_acl` of the row's latest version, which a load stamps on older versions as `_acl_now` when it differs. Then: the version's own `_acl`, and the label's readers in the spec that instant was loaded under, kept in `governed_ontology.reader_history` (one row per load that changed them; the policies ask `governed_ontology.blocked_then`). Role membership has no history in PostgreSQL, so today's is used for both. `apply --reapply` works both parts out for loads made by an older release; a load made from a spec file that was never approved has no recorded readers then, and only today's apply to it.

**Governance.** Versions live in `governed_ontology.ontology_version`. Triggers record the proposer and approver as `current_user`, require each new version to be larger, reject self-approval, and certify a version once it has `min_approvals`. Approvers and `min_approvals` come from the policy in force, the certified version, so a proposal cannot name its own approvers or lower the bar; only before a graph's first certification is a version approved under its own policy. A proposal older than the certified version can no longer be approved, and votes are counted again at certification: a vote from someone the policy in force no longer names does not count. Clients cannot update the table. `apply` takes only the newest certified version, once, and applies it and records it in one transaction under a per-graph lock.

**Keeping a label's meaning.** A new version may not keep a label name that already holds rows while pointing it at another source schema or table, key or pair of endpoints, nor bring back a retired label name with another meaning: `ontology propose` warns and `apply` refuses, because the rows loaded under the old meaning would show up under the new one, to its readers. A new relationship takes a new label name; the old label is retired with its history. A label that only changes its name declares `renamed_from: OLD`: `apply` renames it in place, so rows, ids, history, grants and policies stay, and the same check compares it with the label it renames. `apply` also takes the load lock, and a load that read the previous applied version stops instead of writing under the new one.

**Taking access away.** Applying a spec also removes what the spec no longer grants. Readers dropped from a label lose `SELECT`. A label dropped from the spec is retired: every grant is revoked, PUBLIC included, and its policy becomes `USING (false)`; the next `load` ends its open rows, and the history stays for the owner. A role dropped from `vle_roles` loses `EXECUTE` on the variable-length path and stats functions, as does any role granted it by hand: the functions are database-wide, so the roles every graph trusts are tracked in `governed_ontology.vle_grant` (filled from the applied specs of other graphs, and forgetting graphs that were dropped) and everyone else is revoked. A row whose ACL column is NULL is hidden unless the label says `if_missing: readers`.

**Audit.** The expected visible set is computed in Python from the raw tables, separately from the SQL policies, and compared with what each role gets back from Cypher. Besides the spec's readers, `audit` always probes a temporary role that holds only what PUBLIC holds: it must see nothing, which checks that the policy denies by default even when the spec has no restricted reader.

## Threat model

governed-ontology is alpha software (0.1). This section says whom it trusts, what it keeps from a reader, and what a reader can still learn. Report a way around it as [SECURITY.md](../SECURITY.md) says, not in a public issue.

### Who is trusted

| Role | Trusted with | Why |
| --- | --- | --- |
| Superuser | Everything | PostgreSQL does not apply row-level security to superusers. |
| Owner of the graph's label tables (the role that loads) | Every row, every version, `as_of` ignored | Table owners bypass RLS. Load as the owner, read as reader roles. |
| Operator running `apply` | Changing grants and policies | `apply` writes them. It applies only the newest certified version, once. |
| Approvers named by the policy in force | Changing the ontology, together | A version needs `min_approvals` votes from them, never from its proposer. One approver alone cannot certify unless `min_approvals` is 1. |
| Roles in `vle_roles` (AGE only) | The whole graph's structure | Variable-length paths and graph stats read AGE's cache, which ignores RLS. The plain PostgreSQL store has no such cache and no such role. |
| Claude (`init`: descriptions by default, other `--llm*` flags) | Schema names, types, comments and two counts; row values only with `--llm-samples` | Only `init` calls it. It never sees the graph or a reader's query. |

### Reader roles: the attacker this tool is built for

A reader is any role that is none of the above. It may run any SQL and any Cypher its grants allow, set `search_path`, `governed_ontology.as_of` and `governed_ontology.known_at`, and create objects in a schema it owns.

**A reader cannot:**

| Attempt | What happens | Checked by |
| --- | --- | --- |
| Read a label it has no grant for | Permission error on `MATCH (n:Label)`; the rows are skipped on `MATCH (n)` | `test_label_and_row_level_access`, `test_unlabeled_match_respects_label_grants` |
| Read a row its row ACL hides, at any time | The row is filtered by RLS before any of the reader's own conditions run | `test_label_and_row_level_access`, `audit` |
| Learn a hidden row's value from an error, such as dividing by zero when `name = 'Brook'` | The filter never runs on hidden rows, so no error | `test_an_error_in_a_reader_where_clause_cannot_reveal_a_hidden_row` |
| Reach a hidden vertex through an edge | The edge is hidden unless both endpoints are visible | `test_label_and_row_level_access` |
| Walk a path through hidden vertices, or read graph stats | `age_vle` and the stats functions are denied | `test_variable_length_paths_are_denied_for_untrusted_roles`, `test_global_graph_stats_are_denied_for_untrusted_roles` |
| Shadow `pg_has_role` or `nullif` with a function of its own | The policy helpers pin `search_path` | `test_search_path_shadowing_cannot_bypass_row_acl` |
| Keep access the spec took away, or a grant made by hand | `apply` revokes it, PUBLIC included | `test_a_grant_made_by_hand_outside_any_spec_is_revoked`, `test_removing_a_role_from_vle_roles_revokes_it`, `test_public_grant_on_a_retired_label_is_revoked` |
| Write to the graph | `apply` grants readers no write privileges | Not checked: `audit` compares `SELECT` and `EXECUTE` grants only, so a write grant made by hand is not reported |
| Approve its own proposal, name its own approvers, lower `min_approvals` or forge an approval | Triggers in the database reject it | `test_governance_flow`, `test_a_proposal_cannot_choose_its_own_approvers`, `test_a_proposal_cannot_lower_min_approvals`, `test_search_path_shadowing_cannot_forge_an_approval` |
| Read who proposed or approved what | The governance tables are readable only by proposers and approvers | `test_governance_tables_are_readable_only_by_proposer_and_approvers` |
| Read column statistics of a label | `pg_stats` returns nothing for a table under active RLS | Checked by hand on PostgreSQL 16 |

**A reader can still learn** (metadata that PostgreSQL shows to every role; checked by hand on PostgreSQL 16 with AGE 1.6.0):

| What | Where it shows | Example from the shop demo |
| --- | --- | --- |
| About how many rows a label holds, hidden ones included | `pg_class.reltuples` after `ANALYZE`, and row estimates in `EXPLAIN` | `sales_north` sees 1 current customer; `reltuples` says 5 |
| That rows it cannot see exist | Gaps in the graph ids it can see, which AGE takes from a sequence per label | |
| The name of every label, including ones it has no grant for | `ag_catalog.ag_label` | |
| How the policies decide, but not the values they compare | `pg_policies`, and the filter in `EXPLAIN` output | |
| Every role name and who is a member of which role | `pg_roles`, `pg_auth_members` | The row ACL roles `region_north`, `region_south` |
| Slower or faster answers depending on hidden data | Query timing | Not measured |

If the existence or count of rows is itself secret, keep those rows in a separate database the reader cannot connect to. A separate graph in the same database is not enough: readers can read the AGE catalog and `pg_class` there too.

### The app on your machine

`governed-ontology start` can change its connection and build a graph, so it lets in one browser only.

| Someone who | Meets |
| --- | --- |
| is on the network | A server on 127.0.0.1 only. `--container` listens on the container's addresses: publish its port on 127.0.0.1 |
| has another site open in your browser | A loopback `Host` check, a header other sites cannot send, and a `SameSite=Strict` cookie |
| is another user of your machine | No session: the link works once and is held in memory. Whoever reads your terminal before you open the link can use it first; you then see the refusal, and starting again ends their session |
| looks for the password | It stays in the process's memory, and error texts are cleaned of it. A DSN on the command line is visible to other users of the machine, so prefer the form or `ONTOLOGY_DSN` |

It acts as your login. Build creates what the preview listed, and only when that preview is still the latest one.

### The app for a team

`governed-ontology start --tokens` serves many people from one login, so the login must not lend its rights to anyone.

| Risk | What stops it |
| --- | --- |
| The login's own rights show through | It must be `NOINHERIT`, not a superuser and not `BYPASSRLS`, or the server does not start |
| A person gets another's rows | Every connection starts as the person's role and is checked before anything is asked on it. *View as* accepts only roles that role may switch to, checked on every request |
| A query steps out of its role | It runs as on the [shared MCP server](#how-it-works), where PostgreSQL refuses a change of role until the query ends |
| A stolen or shared key | Keys are 256-bit random values, stored as SHA-256 hashes. Deleting a line ends its sessions. Whoever holds a key reads as its role, so serve it over TLS |
| Another site open in the browser | A `Host` check, a header other sites cannot send, and an `HttpOnly`, `SameSite=Lax` cookie, `Secure` when the public URL is https |
| The page changes the database | There is no connection form and no Build, and reads are read-only transactions |

People can use up the server's or the database's capacity with heavy queries; set limits such as `statement_timeout` on the login.

## Limits

- Superusers and table owners bypass RLS, so they also ignore `as_of`. Load as the owner, query as reader roles.
- Revoking `age_vle`, `age_vertex_stats` and `age_graph_stats` applies to the whole database. Roles in `vle_roles` walk through vertices they cannot see; only the end vertex is filtered. Grant it only to roles that may see the whole graph. Path queries also ignore `as_of`, so a trusted role that needs one instant runs them on a `snapshot`; a snapshot keeps the same revocation, so it does not open path queries to other roles.
- `as_of` is a view filter, not a security boundary: anyone can set it.
- `MATCH (n:Label)` on a label the role has no grant for raises a permission error instead of returning nothing.
- Property-level hiding is not supported.
- The edge policy looks up both endpoints. `apply` indexes them (unless `--no-indexes`, with which a role that reads all edges of a graph of a few hundred thousand rows can wait for minutes); run `apply` once as a superuser (`apply --reapply` for a version that is already applied, for example after upgrading): it marks AGE's `graphid_eq` LEAKPROOF (it only compares two integers), and without that the planner cannot use the indexes under row-level security. On 2,000 customers and 10,000 orders, a reader's one-customer query went from 14 s to 5 ms ([#34](https://github.com/workdd/governed-ontology/issues/34)).
- Rows loaded before `_loaded_at` existed count as known from the start under `known_at`.
- Tested on PostgreSQL 16 with AGE 1.6.0, and on PostgreSQL 17 without AGE for the plain store.

### Meaning and terms

Descriptions and terms describe data, so they are handed out like it. `governed_ontology.label_shapes_for` returns a label's meaning only to roles with `SELECT` on the label, and `governed_ontology.terms_for` returns a term only to roles with `SELECT` on every label the term lists. Both are `SECURITY DEFINER` functions that read the applied spec, which readers cannot read themselves, and both refuse to answer for a role the session cannot act as.

The database cannot tell which labels free text talks about, so the spec does: a term whose key, name, definition, expression or synonyms name a label, or its source table, that is not in its `labels` is refused. An edge's table counts only when no vertex reads it, such as a link table like `order_items`. Adding the label narrows who sees the term. A label's meaning may name only the label itself and an edge's two ends, which its shape already shows. The check reads names, not paraphrases or plurals of them, and descriptions are free text a person approves: a description that spells out another label's rows in other words would still show them to whoever reads the described label.

### The neo4j store

Access is enforced by Neo4j Enterprise privileges written from the spec, not by row-level security; see the [guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise). Readers see the current graph in the graph's database; `as_of` and `known_at` read a time slice, a database holding the versions valid at that instant, with each reader's privileges copied from the graph's database, so a reader sees the versions whose own `_acl` it matches, as the row policies decide per version; time is a view there too, not an access boundary. Slices are dropped by `apply` before it rewrites privileges, and a slice is built only between applies. Role membership is copied into the privileges when `apply` runs, so a membership change takes effect at the next `apply`: until then a role that lost a membership keeps its Neo4j privileges, which `audit` reports as grant drift, and a role that gained one reads nothing new. A load commits in Neo4j before its PostgreSQL load log; the last load time is also kept in Neo4j, so a later load still cannot go back in time after a failure in between, and the next load writes the missing load log row back (its counts are unknown; `status` says so). `apply` rewrites roles one at a time, as Neo4j cannot change several in one transaction; readers' queries wait for an apply in progress (a shared lock on the lock apply holds until its `apply_log` row commits), and after one that stopped or did not commit they are refused and `audit` fails, so no mix of old and new privileges is ever in use. The names of relationship types are visible to every reader, as label names are on AGE. Neo4j Community Edition is refused: it has no privileges.

### The memgraph store

Built like the neo4j store, with access enforced by Memgraph Enterprise label and edge type privileges; see the [guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise). Two things differ. First, those privileges were not measured by this project: Memgraph's privileges and impersonation need a licence key, and its Enterprise terms forbid publishing evaluation results without its written consent. `apply` therefore probes the graph as every reader, and as a user with no grant, before the new privileges count, and fails (leaving reads refused) if any reader sees more than the spec gives it or a probe is refused. The probes cover each label, unlabelled matches, every edge, variable-length and BFS paths; they do not cover indexes or MAGE procedures, and `CALL` is refused on this store for that reason. Second, Memgraph has no condition on a property's value in its privileges, so row ACLs are refused for this store. Memgraph ran a write sent in a read session outside an explicit transaction (measured on 3.15.0), so every query runs in an explicit read transaction that is rolled back. Memgraph Community has no privileges or impersonation and is refused.

### SQL Server

Not a store. SQL Server's node and edge tables take row-level security, but a reader can read a hidden row's values through errors in its own `WHERE` clause, which Microsoft documents and no predicate prevents; `SHORTEST_PATH` does not compile under a policy, and `MATCH` returns edges to hidden nodes unless each edge's predicate repeats its endpoints' checks. Measurements: [SQL Server graph tables with row-level security](sqlserver.md).

### The plain PostgreSQL store

The same policy, on ordinary tables. Label tables inherit `_vertex` or `_edge`; the parents get the policy that re-checks the child's privilege through `tableoid`, as AGE's parents do, and an edge is visible only when both ends are. What changes:

- **No cache that skips row-level security.** Recursive SQL walks only rows the reader may see, so every reader may run it and there is no `vle_roles`. `audit` probes a one-to-three hop walk as every role.
- **Indexes work without a superuser.** Ids are `bigint`, whose equality PostgreSQL already marks LEAKPROOF, so lookups under the policy use the id indexes with no `ALTER FUNCTION`.
- **Nobody else adds a table under the parents.** A table that inherits `_vertex` would show its rows through the parent. `apply` revokes `CREATE` on the graph's schema from `PUBLIC`; give it to no reader.
- **The `sql` tool** runs one prepared statement in a read-only transaction. Its rows are whatever the login's row-level security allows; the statement check only gives a clear message before the database refuses.
- Ids come from one sequence per graph, so gaps show roughly how many rows were written, as AGE's ids do.
