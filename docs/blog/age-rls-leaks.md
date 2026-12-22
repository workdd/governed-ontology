---
title: "Turning on RLS for Apache AGE is not enough: three ways hidden rows leak"
date: 2026-12-21
---

# Turning on RLS for Apache AGE is not enough: three ways hidden rows leak

Apache AGE stores a graph in ordinary PostgreSQL tables: one table per vertex label and one per edge label. That makes an appealing promise for anyone who already guards their data with PostgreSQL roles. Put row-level security (RLS) on the label tables, the thinking goes, and Cypher queries inherit the same rules as SQL.

For one query shape that holds. For at least three others it does not. This post reproduces each leak on a five-row graph, shows the SQL that closes it, and is explicit about what is still visible afterwards. Everything below was run on the `apache/age` Docker images for PostgreSQL 16 with AGE 1.6.0 and PostgreSQL 17 with AGE 1.7.0 on 2026-12-21; both gave the same results. The scripts are linked at the end.

## The setup

A shop graph: two customers in two regions, one payment, and two edges.

```sql
SELECT create_graph('shop');
SELECT * FROM cypher('shop', $$
  CREATE (a:Customer {name: 'Ada',   region: 'north'}),
         (b:Customer {name: 'Brook', region: 'south'}),
         (p:Payment  {amount: 990, card: '4111-xxxx'}),
         (b)-[:PAID]->(p),
         (a)-[:KNOWS]->(b)
$$) AS (x agtype);
```

A role called `reader` should see northern customers only, and no payments at all. It gets `SELECT` on `Customer` and `KNOWS`, nothing on `Payment` or `PAID`, and every label table gets RLS:

```sql
GRANT SELECT ON shop."Customer", shop."KNOWS" TO reader;

ALTER TABLE shop."Customer" ENABLE ROW LEVEL SECURITY;
CREATE POLICY north_only ON shop."Customer" FOR SELECT
  USING (ag_catalog.agtype_access_operator(properties, '"region"'::agtype) = '"north"'::agtype);
ALTER TABLE shop."Payment" ENABLE ROW LEVEL SECURITY;  -- no policy: deny all
ALTER TABLE shop."PAID"    ENABLE ROW LEVEL SECURITY;  -- no policy: deny all
ALTER TABLE shop."KNOWS"   ENABLE ROW LEVEL SECURITY;
CREATE POLICY knows_all ON shop."KNOWS" FOR SELECT USING (true);
```

The reader also gets `SELECT` on the two parent tables, `_ag_label_vertex` and `_ag_label_edge`. Without that grant, `MATCH (n)`, `MATCH ()-[e]->()` and the path query below all fail with `permission denied for table _ag_label_vertex` (graph stats still answer), so anyone who wants readers to run those query shapes at all has to give it. That grant is where the first two leaks come from.

A labeled match behaves as hoped:

```sql
SET ROLE reader;
SELECT * FROM cypher('shop', $$ MATCH (n:Customer) RETURN n.name $$) AS (name agtype);
-- "Ada"            (1 row)
```

`MATCH (n:Payment)` raises a permission error. So far so good.

## Leak 1: an unlabeled MATCH reads the parent table

```sql
SELECT * FROM cypher('shop', $$ MATCH (n) RETURN label(n), properties(n) $$)
  AS (label agtype, props agtype);
```

```
 "Customer" | {"name": "Ada", "region": "north"}
 "Customer" | {"name": "Brook", "region": "south"}
 "Payment"  | {"card": "4111-xxxx", "amount": 990}
```

Every vertex comes back, including the southern customer and a payment from a label the reader has no grant on.

The reason is PostgreSQL inheritance, not a bug in AGE. Each label table inherits from `_ag_label_vertex`. A query against a parent table checks privileges and row-level security on the parent only; the children's grants and policies are not consulted. The parent here has no RLS, so nothing filters. AGE's own regression test for RLS and variable-length paths (`regress/sql/rls_vle.sql`, parts 9 and 11) says the same thing in a comment: an untyped `MATCH` scans the parent label table, which the child table's policy does not filter.

## Leak 2: an untyped edge pattern reads the edge parent

```sql
SELECT * FROM cypher('shop', $$ MATCH ()-[e]->() RETURN type(e), start_id(e), end_id(e) $$)
  AS (type agtype, s agtype, e agtype);
```

```
 "KNOWS" | 844424930131969 | 844424930131970
 "PAID"  | 844424930131970 | 1125899906842625
```

Same mechanism through `_ag_label_edge`: the `PAID` edge the reader has no grant on comes back. Two smaller leaks ride along. The `KNOWS` edge is one the reader may read, but it points at Brook, a customer the reader may not see, so the edge exposes Brook's graph id and the fact that Ada knows someone in the south. And the `PAID` edge's end id falls in the id range AGE gives the `Payment` label, which says a payment exists even before you look at its properties. Per-label RLS on edge tables does not help here, because a policy on `KNOWS` that only looks at the edge row cannot know whether its endpoints are visible.

## Leak 3: variable-length paths and graph stats skip RLS entirely

```sql
SELECT * FROM cypher('shop', $$ MATCH (a:Customer)-[*1..2]->(m) RETURN a.name, m $$)
  AS (start agtype, reached agtype);
```

```
 "Ada" | {"id": 844424930131970,  "label": "Customer", "properties": {"name": "Brook", "region": "south"}}::vertex
 "Ada" | {"id": 1125899906842625, "label": "Payment",  "properties": {"card": "4111-xxxx", "amount": 990}}::vertex
```

The start vertex was filtered (only Ada), but the walk went straight through hidden rows and returned them with their properties. `age_graph_stats('"shop"')` likewise reports three vertices and two edges to a reader that should see one vertex.

This one is different in kind. Variable-length paths and the stats functions read AGE's global graph cache, which is filled by a direct heap scan. As the description of [apache/age#2561](https://github.com/apache/age/pull/2561) puts it, that scan "does not go through the planner or executor, so the row-level security policies and table privileges that MATCH receives automatically are not applied to traversal". The pull request adds a setting, `age.enforce_rls_in_traversal` (on by default), that checks `SELECT` privileges on each label and loads RLS-protected labels through SPI so policies apply. It was merged into `master` on 2026-09-29. As of 2026-12-21, the newest tags on GitHub are the 1.8.0 release candidates from July and September 2026, both cut before the merge, so no released AGE version includes it. Until one does, the only way I know to stop this leak is to keep untrusted roles from calling the functions at all.

## Closing all three by hand

The fixes fit on one screen. On the parent tables, re-check the child's privilege through `tableoid` and repeat the child's row rule:

```sql
ALTER TABLE shop._ag_label_vertex ENABLE ROW LEVEL SECURITY;
CREATE POLICY parent_read ON shop._ag_label_vertex FOR SELECT USING (
  has_table_privilege(tableoid, 'SELECT')
  AND (tableoid <> 'shop."Customer"'::regclass
       OR ag_catalog.agtype_access_operator(properties, '"region"'::agtype) = '"north"'::agtype));
```

On edges, the parent and every edge label table get a rule that both endpoints must be visible. The subqueries run under the reader's own policies, so "visible" means the same thing everywhere:

```sql
ALTER TABLE shop._ag_label_edge ENABLE ROW LEVEL SECURITY;
CREATE POLICY parent_read ON shop._ag_label_edge FOR SELECT USING (
  has_table_privilege(tableoid, 'SELECT')
  AND EXISTS (SELECT 1 FROM shop._ag_label_vertex v WHERE v.id = start_id)
  AND EXISTS (SELECT 1 FROM shop._ag_label_vertex v WHERE v.id = end_id));
-- and the same EXISTS pair on shop."KNOWS" in place of USING (true)
```

And revoke `EXECUTE` on the cache-backed functions from `PUBLIC`:

```sql
REVOKE EXECUTE ON FUNCTION ag_catalog.age_vle(agtype, agtype, agtype, agtype, agtype, agtype, agtype) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ag_catalog.age_vle(agtype, agtype, agtype, agtype, agtype, agtype, agtype, agtype) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ag_catalog.age_vertex_stats(agtype, agtype) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ag_catalog.age_graph_stats(agtype) FROM PUBLIC;
```

The same probes as `reader` afterwards:

| Query | Before | After |
| --- | --- | --- |
| `MATCH (n:Customer)` | Ada | Ada |
| `MATCH (n)` | Ada, Brook, the payment | Ada |
| `MATCH ()-[e]->()` | `KNOWS`, `PAID` | no rows (Brook is hidden, so `KNOWS` is too) |
| `MATCH (a:Customer)-[*1..2]->(m)` | Brook, the payment | permission denied for function `age_vle` |
| `age_graph_stats` | 3 vertices, 2 edges | permission denied |

The revoke has a cost. `age_vle` is database-wide, so no untrusted role can run a variable-length path on any graph in that database. Roles that need paths have to be trusted with the whole graph's structure.

## Where governed-ontology fits

I hit these leaks while building [governed-ontology](https://github.com/workdd/governed-ontology), a Python tool that builds a graph from a relational schema and serves it to AI agents over MCP. Its approach is not to ask people to write the policies above. Each label in an approved spec lists its readers, and optionally a row ACL and valid-time columns; `apply` turns that into grants, label policies, the two parent-table policies, the endpoint rule for edges, and the `EXECUTE` revocation, granting the path functions only to roles the spec names in `vle_roles`. A label that drops out of the spec is retired with `USING (false)`. The repository's [security notes](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated) record the same matrix as above on PostgreSQL 16 with AGE 1.6.0.

Generating the policies is half of it; the other half is checking them. `audit` computes in Python, from the raw tables and separately from the SQL, which rows each role should see, then runs Cypher as each role (labeled match, any vertex, any edge, paths) and reports any difference. It also probes a temporary role holding only what `PUBLIC` holds, which must see nothing. The end-to-end tests cover each leak by name, for example `test_unlabeled_match_respects_label_grants` and `test_variable_length_paths_are_denied_for_untrusted_roles`.

The MCP server logs in as one database role and never switches, so an agent that is talked into asking for hidden rows gets what that role would get: a permission error or no rows.

## What this does not protect

The threat model is a reader role that can run any SQL or Cypher its grants allow. Some things are outside it or still visible, and the project's [threat model](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model) lists them. The short version:

- **Trusted roles see everything.** Superusers and table owners bypass RLS in PostgreSQL. Roles in `vle_roles` walk paths through vertices they cannot see. Load as the owner, read as reader roles.
- **Metadata leaks.** A reader can still see roughly how many rows a label holds (`pg_class.reltuples` after `ANALYZE`, and `EXPLAIN` estimates), gaps in graph ids, every label name in `ag_catalog.ag_label`, policy text in `pg_policies`, and role names and memberships. The ids in leak 2 above are the same kind of signal. If the existence or count of rows is secret, those rows belong in a separate database.
- **Timing** was not measured.
- **No property-level hiding.** A role either sees a row or does not.
- **Errors, not silence.** `MATCH (n:Label)` on an ungranted label raises an error, which tells the reader the label exists.
- **Policies cost time, and the fast path needs one superuser step.** The endpoint rule makes each edge look up two vertices. In governed-ontology's own measurement on 2,000 customers and 10,000 orders, a reader's query for one customer's orders took 14,119 ms. Two changes brought it to 5 ms: writing the row condition into each policy instead of calling functions the planner cannot inline, and marking AGE's `graphid_eq` `LEAKPROOF` so the planner may use the id indexes under RLS ([#35](https://github.com/workdd/governed-ontology/pull/35), for [issue #34](https://github.com/workdd/governed-ontology/issues/34)). Marking a function `LEAKPROOF` needs a superuser. I did not time the hand-written policies above.
- **Tested versions.** The project is alpha. CI runs on PostgreSQL 16 with AGE 1.6.0, and on PostgreSQL 17 without AGE for its plain-PostgreSQL store. It has not been tested against AGE `master` with #2561.

When an AGE release ships #2561, leak 3 should close in AGE itself and the revoke may become unnecessary; that is worth re-measuring rather than assuming. Leaks 1 and 2 come from table inheritance, so the parent-table policies will still be needed.

## Try it

- The reproduction used here, as three files to run with `psql` as a superuser on an empty database with AGE: [setup.sql](https://github.com/workdd/governed-ontology/blob/main/docs/blog/age-rls-leaks/setup.sql), then [probe.sql](https://github.com/workdd/governed-ontology/blob/main/docs/blog/age-rls-leaks/probe.sql) to see the leaks, [fix.sql](https://github.com/workdd/governed-ontology/blob/main/docs/blog/age-rls-leaks/fix.sql), and probe.sql again.
- [demos/](https://github.com/workdd/governed-ontology/tree/main/demos) in governed-ontology: the same shop on Apache AGE, on plain PostgreSQL and on Neo4j Enterprise, each started with one `docker compose` command. The plain-PostgreSQL and Neo4j demos check every role's answer themselves.
- The [live demo](https://workdd.github.io/governed-ontology/demo/shop/#compare) shows one Cypher query side by side for four roles.

If you find a way around any of this, the project asks for a private report as described in [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md) rather than a public issue.
