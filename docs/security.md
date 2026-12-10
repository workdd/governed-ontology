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
- **Claude** is called only by `init --llm` (once per value-only candidate) and `init --llm-propose` (once per table, with the schema of every table). It gets names, types, comments and counts; row values only with `--llm-samples`.

**Access.** Each label table gets `GRANT SELECT` for its readers and an RLS policy. The parent tables get a policy that re-checks the child table's privilege through `tableoid`. An edge is visible only when both endpoints are. A row ACL is stored as an `_acl` property and checked with `pg_has_role`; if the role does not exist, nobody but the owner sees the row. Helper functions pin `search_path`, so a user cannot shadow `pg_has_role` from a schema of their own. Readers get no write privileges.

**Time.** Every vertex and edge carries `_key`, `_valid_from` and `_valid_to`. A load at time T closes changed or removed versions at T, creates new ones from T, and moves edges whose endpoint got a new version. At any instant there is one version per key, and edges connect versions valid at that instant. Loads must move forward in time. `governed_ontology.as_of` defaults to now. Each load also stamps `_loaded_at` and `_closed_at` with its wall-clock time, so `governed_ontology.known_at` shows the graph as it stood at a past moment, before later loads changed it; `as_of` then defaults to `known_at`.

**Governance.** Versions live in `governed_ontology.ontology_version`. Triggers record the proposer and approver as `current_user`, require each new version to be larger, reject self-approval, and certify a version once it has `min_approvals`. Approvers and `min_approvals` come from the policy in force, the certified version, so a proposal cannot name its own approvers or lower the bar; only before a graph's first certification is a version approved under its own policy. A proposal older than the certified version can no longer be approved, and votes are counted again at certification: a vote from someone the policy in force no longer names does not count. Clients cannot update the table. `apply` takes only the newest certified version, once, and applies it and records it in one transaction under a per-graph lock.

**Taking access away.** Applying a spec also removes what the spec no longer grants. Readers dropped from a label lose `SELECT`. A label dropped from the spec is retired: every grant is revoked, PUBLIC included, and its policy becomes `USING (false)`; the next `load` ends its open rows, and the history stays for the owner. A role dropped from `vle_roles` loses `EXECUTE` on the variable-length path and stats functions, as does any role granted it by hand: the functions are database-wide, so the roles every graph trusts are tracked in `governed_ontology.vle_grant` (filled from the applied specs of other graphs, and forgetting graphs that were dropped) and everyone else is revoked. A row whose ACL column is NULL is hidden unless the label says `if_missing: readers`.

**Audit.** The expected visible set is computed in Python from the raw tables, separately from the SQL policies, and compared with what each role gets back from Cypher.

## Limits

- Superusers and table owners bypass RLS, so they also ignore `as_of`. Load as the owner, query as reader roles.
- Revoking `age_vle`, `age_vertex_stats` and `age_graph_stats` applies to the whole database. Roles in `vle_roles` walk through vertices they cannot see; only the end vertex is filtered. Grant it to roles that may see the whole graph, or run path queries on a `snapshot`.
- `as_of` is a view filter, not a security boundary: anyone can set it.
- `MATCH (n:Label)` on a label the role has no grant for raises a permission error instead of returning nothing.
- Property-level hiding is not supported.
- The edge policy looks up both endpoints. On large graphs, run `apply --indexes`, and run `apply` once as a superuser (`apply --reapply` for a version that is already applied, for example after upgrading): it marks AGE's `graphid_eq` LEAKPROOF (it only compares two integers), and without that the planner cannot use the indexes under row-level security. On 2,000 customers and 10,000 orders, a reader's one-customer query went from 14 s to 5 ms ([#34](https://github.com/workdd/governed-ontology/issues/34)).
- Rows loaded before `_loaded_at` existed count as known from the start under `known_at`.
- Tested on PostgreSQL 16 with AGE 1.6.0.
