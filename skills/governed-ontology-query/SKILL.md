---
name: governed-ontology-query
description: >-
  Answer questions from a governed-ontology graph through its MCP server: find the labels the
  login may read, write read-only Cypher (or SQL when the graph is in plain PostgreSQL), ask about the past with as_of or about what a report
  showed with known_at, and explain permission errors and empty results correctly. Use when an
  agent queries a graph served by `governed-ontology mcp`.
license: Apache-2.0
---

# Querying a governed-ontology graph

The MCP server logs in as one database user and never changes role. PostgreSQL decides what that
user sees, so the answer is limited to what this login may see. Say so when it matters.

## Tools

| Tool | Use |
| --- | --- |
| `whoami` | The login and the roles it belongs to. Start here when access is in question |
| `labels` | The labels this login can read, with properties, edge endpoints, the row ACL column and what each label and property means |
| `terms` | Business terms and metrics defined on labels this login can read: definition, an expression to adapt, the labels to use |
| `definitions` | Approved business rules (what counts as, say, a paid order) and metrics on labels this login can read |
| `metric` | Compute an approved metric over the rows this login may see, per group; `since`/`until` bound its time field, `as_of` reads the past. Prefer it to writing the aggregate yourself |
| `query` | Read-only Cypher. `columns` names the RETURN items in order; `as_of` and `known_at` take ISO dates; `max_rows` up to 1000 |
| `sql`, `neighbors`, `paths` | Offered instead of `query` when the graph is kept in plain PostgreSQL tables (see below) |
| `versions`, `spec`, `diff` | The ontology's versions, a spec as YAML, and what changed between two versions |
| `timeline` | The instants that can be read again: loads, approvals and tags. A tag's name works as `as_of` |
| `changes` | What was added, removed and changed between two instants, as this login sees it. Name the labels in `not_compared` when you report it |
| `propose` | Only when the server runs with `--allow-propose`. A person must still approve |

## How to answer

1. Call `labels` first and build queries only from the labels, properties and edge directions it
   returns. When the question uses a business word such as revenue, call `terms` and build the query
   from the term's labels and expression. When `definitions` has a metric for the question, call `metric`
   instead of writing the aggregate: it is the agreed definition, filtered as approved. Edge direction matters: `(a)-[:E]->(b)` follows the spec's `from` and `to`.
2. Name every RETURN item in `columns`, in order.
3. **The past:** `as_of: "2026-01-15"` answers "what was true then". Versions start at the load time,
   or at the source's change-time column when the label has `valid_from`.
4. **What a report showed:** `known_at` returns what the graph held at that moment, before later
   loads corrected it. Use it for audits; `as_of` defaults to it.
5. Write clauses are refused. Do not try to change data.

## A graph in plain PostgreSQL

When the server offers `sql` instead of `query`, the graph is kept in ordinary tables. Each label is a
table (quote its name: `"Customers"`) with `id` and `properties` (jsonb, read with `->>`); edge tables
add `start_id` and `end_id`. `_vertex` and `_edge` hold every vertex and edge the login may see.

- `sql`: one read-only statement, e.g. `SELECT id, properties->>'name' AS name FROM "Customers"`.
  Join an edge table on `start_id` and `end_id` to follow a relation in its direction.
- `neighbors`: the edges at a vertex id and the vertex at the other end of each.
- `paths`: paths of 1 to 4 hops from a vertex id, optionally to `end_id`. Recursive SQL is allowed
  too; it only walks what the login may see.

## Reading the result

| Result | What it means | What to tell the user |
| --- | --- | --- |
| Permission error on a label | The login is not a reader of that label | The login cannot read that label. Do not retry under another role |
| No rows | Either nothing matches, or the rows are hidden by a row ACL, valid time, or an endpoint the login cannot see | Say the result may be limited by access; do not claim the data does not exist |
| Variable-length path or graph stats denied (AGE) | Those AGE functions ignore row-level security, so only trusted roles may run them | Rewrite the query with fixed-length hops, such as `(a)-[:E]->()-[:F]->(b)` |
| A label name returns nothing although it existed before | The label may have been renamed | Check `versions` and `diff` for a `renamed` change and use the new name |

Never ask the user for a more privileged DSN to get around an empty or denied result. Tell them
which label or role is missing so a person can decide.
