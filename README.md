# ageguard

Build [Apache AGE](https://age.apache.org/) graphs from a relational source and keep two things that usually get lost on the way:

- **who may see what.** Source table grants become label grants, a source column can decide which role sees each row, and the generated row-level security closes the Cypher paths that bypass plain RLS.
- **what the graph looked like at a given time.** Each load stores changed vertices and edges as new versions, and `SET ageguard.as_of = '2026-01-15'` makes every Cypher query see the graph at that instant.

Ontology changes go through propose, approve and certify steps that PostgreSQL enforces itself, and `ageguard audit` logs in as each role and reports anything it can see but should not.

## Why policies are generated, not hand-written

Plain RLS on AGE label tables is not enough. Measured on PostgreSQL 16 with AGE 1.6.0:

| Cypher | RLS on label tables only | + parent-table and edge-endpoint policies | + EXECUTE revoked on global-graph functions |
| --- | --- | --- | --- |
| `MATCH (n:Label)` | blocked | blocked | blocked |
| `MATCH (n)` | **leaks** | blocked | blocked |
| `MATCH ()-[e]->()` | **leaks** | blocked | blocked |
| `MATCH ()-[*2]->()` | **leaks** | **leaks** (walks through hidden vertices) | denied |
| `vertex_stats(n)`, `age_graph_stats` | **leaks** | **leaks** | denied |

`MATCH (n)` reads the parent table `_ag_label_vertex`, where only the parent's policy applies. Variable-length paths and graph stats read AGE's global graph cache, which ignores RLS. ageguard generates policies for all of these and verifies the result with `ageguard audit`.

## Install

```bash
pip install git+https://github.com/workdd/ageguard
# or, from a checkout
uv sync
```

Requires Python 3.11+, PostgreSQL with the AGE extension. Tested on PostgreSQL 16 and AGE 1.6.0.

## Quickstart

The example schema in `examples/shop/source.sql` is synthetic: customers, products, orders and payments, with `sales`, `support` and `finance` roles and one role per region.

```bash
export AGEGUARD_DSN=postgresql://postgres:secret@localhost:5432/shop
export AGEGUARD_SOURCE_DSN=$AGEGUARD_DSN
psql "$AGEGUARD_DSN" -c 'CREATE EXTENSION IF NOT EXISTS age' -f examples/shop/source.sql

# 1. draft a spec from the source schema and grants
ageguard init --schema shop --graph shopgraph -o ontology.yaml
#    then edit ontology.yaml: add a row ACL and the approvers (see below)

# 2. check readers against the source grants, and preview the SQL
ageguard grants ontology.yaml
ageguard policy render ontology.yaml

# 3. propose, approve as a different role, apply
ageguard ontology install
ageguard ontology propose ontology.yaml
AGEGUARD_DSN="$AGEGUARD_DSN?options=-c%20role%3Dreviewer" \
  ageguard ontology approve --graph shopgraph --version 1
ageguard apply --graph shopgraph

# 4. load, change the source, load again
ageguard load --graph shopgraph --as-of 2026-01-01
ageguard load --graph shopgraph --as-of 2026-02-01

# 5. check every reader role for leaks
ageguard audit --graph shopgraph
```

A reader then queries as usual, optionally at a past instant:

```sql
SET ageguard.as_of = '2026-01-15';
SELECT * FROM cypher('shopgraph', $$ MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c) RETURN c.name $$) AS (name agtype);
```

## The spec

```yaml
graph: shopgraph
version: 1
source: {schema: shop}
governance: {approvers: [ontology_owner], min_approvals: 1}
policy: {vle_roles: [graph_admin]}      # may run variable-length paths and graph stats
labels:
  Customers:
    kind: vertex
    source: {table: customers, key: [id]}
    properties: [id, name, region, email]
    readers: [finance, sales, support]  # from the source table's SELECT grants
    row_acl: {column: region, role: "region_{value}"}   # a row is visible to members of region_<region>
  ORDERS_CUSTOMER:
    kind: edge
    source: {table: orders, from: Orders, to: Customers, from_columns: [id], to_columns: [customer_id]}
    readers: [finance, sales]
```

`ageguard init` writes everything except `row_acl`, `governance` and `policy`. Tables without a primary key, and foreign keys that do not reference a primary key, are skipped with a warning. Roles with column-level grants only are reported, since RLS hides rows, not properties: put such columns in a label of their own.

## Commands

| Command | What it does |
| --- | --- |
| `init` | Draft a spec from a source schema: tables with a primary key become vertex labels, foreign keys become edge labels, SELECT grants become readers |
| `grants` | Compare a spec's readers with the source grants; exit code 1 on drift |
| `diff OLD NEW` | Changes between two specs; added readers, removed row ACLs and new trusted roles are flagged `[ACCESS WIDENED]` |
| `policy render` | Print the access SQL for a spec |
| `ontology install` / `propose` / `approve` / `status` | Versioned, approved ontology changes |
| `apply` | Create labels and apply the policy of the newest certified version |
| `load` | Load the source as a new point-in-time version |
| `audit` | Run label, unlabeled, edge and variable-length probes as each role; exit code 2 on a leak |
| `snapshot` | Copy the graph as of one instant into a new graph with the same policy |

## How it works

**Access.** Each label table gets `GRANT SELECT` for its readers and an RLS policy. The parent tables get a policy that re-checks the child's privilege through `tableoid`. An edge is visible only when both its endpoints are. Row ACLs are stored as an `_acl` property and checked with `pg_has_role`; a role that does not exist sees nothing. Helper functions pin `search_path`, so a user cannot shadow `pg_has_role` from a schema of their own. Readers get no write privileges.

**Time.** Every vertex and edge carries `_key`, `_valid_from` and `_valid_to`. A load at time T closes changed or removed versions at T and creates new ones from T, and moves edges whose endpoint got a new version. At any instant there is one version per key, and edges connect versions valid at that instant. Loads must move forward in time. `ageguard.as_of` defaults to now.

**Governance.** Versions live in `ageguard.ontology_version`. Triggers set the proposer and approver to `current_user`, require new versions to be larger, reject self-approval and approvers outside `governance.approvers`, and certify a version once it has `min_approvals`. Clients cannot update the table directly. `apply` takes only the newest certified version, once.

**Audit.** The expected visible set is computed in Python from the raw tables, separately from the SQL policies, then compared with what each role gets back from Cypher.

## Limits

- Superusers and table owners bypass RLS, and so they also ignore `ageguard.as_of`. Load as the owner, query as reader roles.
- Revoking `age_vle`, `age_vertex_stats` and `age_graph_stats` applies to the whole database. Roles in `vle_roles` can walk through vertices they cannot see; only the end vertex is filtered. Give it to roles that may see the whole graph, or run path queries on a `snapshot`.
- `ageguard.as_of` is a view filter, not a security boundary: anyone can set it.
- `MATCH (n:Label)` on a label a role has no grant for raises a permission error rather than returning nothing.
- Property-level hiding is not supported (RLS works on rows).
- The edge policy runs an `EXISTS` lookup per endpoint. On large graphs add indexes on `id`, `start_id` and `end_id`.
- Only valid time is queryable. `_loaded_at` records load time for a later transaction-time axis.

## Development

```bash
uv sync
uv run pytest            # integration tests start apache/age:release_PG16_1.6.0 in Docker
```

Design notes: [docs/design.md](docs/design.md) (Korean).

## License

Apache-2.0
