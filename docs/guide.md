# Guide

The full walkthrough and reference. Back to the [README](../README.md). The overview part is also in [Korean](guide.ko.md) and [Chinese](guide.zh-CN.md).

## Try it in five minutes

On your own database, `governed-ontology quickstart --dsn postgresql://... --schema SCHEMA --graph GRAPH` does every step below in one command. It ends with a `governed-ontology start` command, to look at the graph in the browser, and a `claude mcp add` command for the reader role that may read the most labels. It needs Python 3.11 or newer (on an older one, pip says only `No matching distribution found`) and no API key. The login must be able to create a schema and a role, or be a superuser where Apache AGE is installed. Version 1 is approved by `GRAPH_approver`, a role it creates and grants to you (`--approver` picks another); before other people rely on the graph, set `governance.approvers` to real reviewers. The rest of this section runs the steps one at a time on a synthetic shop.

To only look first, with nothing installed but Docker, this starts the app on a made-up market and prints a link to open:

```bash
git clone https://github.com/workdd/governed-ontology && cd governed-ontology
docker compose up        # docker compose down --volumes removes it
```

To run each step yourself:

```bash
pip install governed-ontology
# optional: a model to write the descriptions, see "Which model writes the descriptions"

docker run -d --name age -e POSTGRES_PASSWORD=secret -p 5432:5432 apache/age:release_PG16_1.6.0
export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
export ONTOLOGY_SOURCE_DSN=$ONTOLOGY_DSN

# a small synthetic shop: customers, products, orders, payments, and team/region roles
psql "$ONTOLOGY_DSN" -c 'CREATE EXTENSION IF NOT EXISTS age' -f demos/shop/source.sql
psql "$ONTOLOGY_DSN" -c 'CREATE ROLE reviewer IN ROLE ontology_owner' \
                     -c 'CREATE ROLE sales_north IN ROLE sales, region_north'
```

**1. Draft the ontology** from the source schema and its grants, including relations that have no foreign key:

```bash
governed-ontology init --schema shop --graph shopgraph --llm-naming -o ontology.yaml
```

```
infer: naming (llm:claude-opus-5-5): patterns=['{table}_{key}'] prefixes=[] aliases=2
infer: reviews.product_id -> products.id [name_rule, inclusion 100% of 2] accepted
infer: 19 name-less candidate(s) not checked: only a judge (--llm) can accept them
infer: 1 relation(s) added: REVIEWS_PRODUCT
```

The draft has every label and reader. Add what only you know, such as the row ACL and the approvers. `demos/shop/ontology.yaml` is the finished version used below.

**2. Review, approve, apply.** The approver must be a different role from the proposer:

```bash
governed-ontology ontology install
governed-ontology ontology propose demos/shop/ontology.yaml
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

Two more buckets show up when they apply. `dangling_edges` counts edge rows whose key points at a row that does not exist. `no_relation` counts edge rows with a NULL key: the source row has no such relation, so no edge is made.

**4. Query as a role, at a time:**

```sql
SET ROLE sales_north;                          -- sees northern customers only
SET governed_ontology.as_of = '2026-01-15';    -- as they were in January
SELECT * FROM cypher('shopgraph', $$
  MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name
$$) AS (name agtype);
```

`sales_north` gets `Ada` and `Cyd` in January and `Ada L.` and `Cyd` after February 1. `sales` alone gets no customers, because it is in no region role.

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

## Step by step on your own database

`quickstart` approves version 1 for you. Each step on its own, for a graph others will use:

```bash
pip install governed-ontology
ant auth login                                  # or ANTHROPIC_API_KEY, for --llm-naming and the descriptions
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

The same steps on a synthetic shop database, with their output: [try it in five minutes](#try-it-in-five-minutes).

## What it does

**Status: alpha.** Every release is tested in CI on PostgreSQL 16 with AGE 1.6.0, and on PostgreSQL 17 without AGE for the plain store. Reader roles cannot reach hidden rows, edges or paths through any Cypher shape, nor learn a hidden value from an error. They can still see catalog metadata that PostgreSQL shows to every role: approximate row counts, label names, policy text and role names. Superusers, table owners and roles in `vle_roles` are trusted with the whole graph. The LLM options of `init` are experimental. Details: [threat model](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model). Found a way around it? See [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md).

**Scope.** A governed graph projection of relational data: tables and keys become labels and edges, and access, history and change approval come with them. On top of that mapping it keeps what labels mean and the business terms defined on them, drafted by an LLM and approved like the rest of the spec; each role gets only the meaning of labels it can read. It does not model ontological constraints such as class hierarchies or axioms.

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

## Graph stores

The graph lives in Apache AGE, queried with Cypher, or in plain PostgreSQL tables, queried with read-only SQL plus neighbour and path lookups. The plain store needs no extension, so it runs on managed PostgreSQL services where AGE cannot be installed. Both use the same spec, approval, row-level security, history and audit; a database without AGE gets the plain store with nothing to configure ([guide](#without-age-plain-postgresql)). A graph can also live in Neo4j Enterprise, where Neo4j's own privileges enforce access and approval, the load log and role membership stay in PostgreSQL ([guide](#neo4j-enterprise)). It can live in Memgraph Enterprise the same way, with label-level access only ([guide](#memgraph-enterprise)).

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

## Sources

The relational source that `init`, `grants`, `load` and `simulate` read can be PostgreSQL or MariaDB/MySQL; the graph stays in one of the stores above.

| Source | `--source` | Readers come from | Tested in CI |
| --- | --- | --- | --- |
| PostgreSQL | `postgresql://...` | table ACLs (`SELECT` grants) | PostgreSQL 16 and 17 |
| MariaDB, MySQL | `mysql://user:password@host:3306/database`, needs `pip install 'governed-ontology[mariadb]'` | `mysql.tables_priv`, `mysql.db`, `mysql.columns_priv`: give the login `SELECT` on them, or readers are reported as unconfirmed and `load` never revokes on them | MariaDB 11.4; MySQL uses the same driver and catalog, not run in CI |

On MariaDB a database plays the part of a schema (`--schema` defaults to the DSN's database), a grantee's host is dropped (`'alice'@'%'` reads as the role `alice`, which must exist in the graph database), and relations are checked with exact, case-sensitive comparison, as graph keys are ([guide](#mariadb-and-mysql-sources)).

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

Versions start at the load time unless a label names a source column with each row's change time: `source: {table: customers, key: [id], valid_from: updated_at}`. A new or changed row then starts at that value and ends the version it replaces there; an edge never starts before its two endpoint versions. When the value is NULL, later than the load, or not after the version it replaces, the load time is used and counted under `valid_from_fallback` in the load's stats. Deleted rows still end at the load time. `init --valid-from-column updated_at` sets it on every table that has that column as a date or timestamp.

To rename a label without losing its history, give it the new name and `renamed_from: OLD_NAME`. `apply` renames the AGE label in place, `diff` shows `renamed`, and the next `load` changes nothing. A rename must keep the label's source, key and endpoints. After the rename, a query under the old name returns no rows rather than an error.

A label can take its row ACL from a parent instead of a column of its own, as retrieval chunks take the access of their document: `row_acl: {from: PASSAGE_NOTE}` gives each passage the `_acl` its note gets, through the edge `PASSAGE_NOTE` read from the passage's own table. A passage whose note is missing follows its own `if_missing` (deny by default). When the note's access changes, the next load starts new passage versions, so `as_of` shows who could retrieve a passage at any time. `audit` judges each passage by its note's column, not by the passage's stored `_acl`. One level only: the parent must have a column row ACL. The example in `demos/notes` shows it end to end.

`init` fills in everything except `row_acl`, `governance` and `policy`. A table without a primary key whose only two foreign keys reference vertices becomes an edge: it points from the foreign key whose first column comes first in the table to the other one. Other tables without a primary key are skipped, as are foreign keys that do not reference a primary key, and it warns about roles that can read only some columns: RLS hides rows, not properties, so such columns belong in a label of their own.

### Tables that declare no key

An export loaded as is, or a legacy table, often declares no primary key at all. A table becomes a vertex only through a key, so `init` looks for one in the rows of every table that declares no primary key, no unique key and no foreign key (a table with foreign keys may be a link table and is left to the rule above):

- A column is a key candidate when, in every row, it has a value that is not NULL, not an empty or whitespace-only string, at most 128 characters long, and different from every other row's. Strings are compared exactly, as graph keys are, so `'ab'` and `'AB'` are two values. Fractional numbers, dates, booleans, JSON and binary columns are not candidates.
- The primary key is the candidate whose name says identifier (`id`, `uuid`, `<table>_id`, `<table>_no`, ...), else the first in column order; columns with whitespace in their values come last. The other candidates become unique keys, so naming patterns can point at them, when the table has at least 3 rows (in a smaller table every column is distinct).
- Such a key is weaker evidence than a declared one: it holds for the rows read now, and nothing stops a later row from repeating it. The vertex label says so in `inferred` (`method: data_key`, the rows checked and why), `diff` marks it `[INFERRED]`, and a relation that points at it carries `target_key: from data, not declared`. If a later row repeats the key, `load` stops with `duplicate key` instead of merging rows.
- A table with more than 1,000,000 rows by the catalog's estimate is not scanned; `init` warns and you declare its key. `--no-keys-from-data` turns the whole step off.

```yaml
  Device:
    source: {table: device, key: [id]}
    inferred: {method: data_key, values_checked: 56, also_distinct: [serial],
               reason: "no declared key; id is distinct, not null and not blank in all 56 rows read"}
```

### Several source schemas

One spec can read tables from more than one schema of the same database. Repeat `--schema`, or list the schemas with commas; the first is the default:

```bash
governed-ontology init --schema org --schema ref,docs --graph orggraph --naming naming.yaml -o ontology.yaml
```

```yaml
source: {schema: org, extra_schemas: [ref, docs]}
labels:
  Users:
    source: {table: users, key: [id]}          # org.users
  Position:
    source: {table: ref.position, key: [positioncode]}
  DOC_OUCODE:
    source: {table: docs.doc, from: Doc, to: Dept, from_columns: [id], to_columns: [oucode]}
```

- A table in the default schema is named as before; a table in another schema is named `schema.table`. The prefix counts only when it is listed in `extra_schemas`, so a spec without `extra_schemas` reads exactly as before.
- Labels take the table's own name. When two schemas have a table of the same name, the first one keeps it and the other gets its schema in front (`ref.dept` becomes `RefDept` when `Dept` is taken).
- Declared foreign keys and inferred relations may cross schemas. Naming patterns see the table name without its schema, and an alias may name a table without its schema when no other schema has a table of that name.
- `load`, `grants`, `impact` (`schema.table.column`), `--from-spec` and the source checks before a load read every schema in the spec. `diff` shows a change in the list as `(source)`.

### Drafting again after a review

When the source schema changes, draft again from the spec you reviewed instead of from scratch:

```bash
governed-ontology init --schema shop --graph shopgraph --from-spec ontology.yaml -o ontology-v2.yaml --strict
```

Labels are matched by what they read, not by name: a vertex by its source table, an edge by its table and the columns of both ends, in either direction. A matched label keeps the reviewed name, direction, key, `row_acl` and properties; `governance`, `policy`, `naming` and `exclude` come along, and `version` goes up by one. Edges you added by hand stay while their columns exist.

It never widens access. A label keeps only the readers that still have SELECT on its table and the properties that still exist; roles granted or columns added at the source since the review are reported, not added. Labels whose table or columns are gone are dropped and reported.

`exclude` in the reviewed spec lists sources to leave out of every re-draft: `payments` leaves out a table and the edges on it, `orders:warehouse_id` leaves out the edge of that foreign key. With `--strict`, a drafted label the reviewed spec neither has nor excludes fails the run, so a new table cannot reach the graph without review.

## Inferring relations

`init` can look for columns that reference another table without a declared foreign key. No naming rule is built in: name candidates come only from the schema's own naming conventions, which Claude reads or you write.

| Option | Candidates come from | LLM calls |
| --- | --- | --- |
| `--naming FILE` | The `naming` section of a file you wrote, or of an earlier spec | None |
| `--llm-naming` | Naming conventions Claude reads from the schema | One per schema |
| `--llm-propose` | Relations Claude proposes after reading the schema, to primary, unique or composite keys | One per table |
| `--llm-describe` (on by default; `--no-llm-describe` skips it) | Descriptions, synonyms and business terms ([meaning and terms](#meaning-and-terms)) | One per 30 tables, plus one for terms |
| `--llm` (optional) | Adds values contained in a key; Claude judges these name-less ones | One per name-less candidate that passes the data check |
| `--vector` (optional) | Adds values contained in a key; a local embedding model decides among these name-less ones ([vector candidates](#vector-candidates-no-llm)) | None |

Start with `--llm-naming`. Add `--llm-propose` when the schema has references that patterns cannot describe, such as composite code tables. `--llm` is rarely worth it: on the BIRD benchmark it found no key that `--llm-naming` missed, with 367 LLM calls against 10. With `--llm-propose`, `--llm` does nothing: proposal mode makes no value-only candidates, so the judge is never called.

**Experimental.** The three LLM options are new. Their prompts were measured on BIRD ([benchmark](../bench/README.md)), but the Anthropic SDK calls that `init` makes are tested only with a stub client, not against the live API. Review every inferred relation before you approve a spec; a refusal, an API error or an unreadable answer adds nothing.

**With another model.** With `ONTOLOGY_LLM_ENDPOINT` set, all of these calls go to that endpoint instead of Claude ([settings](#which-model-writes-the-descriptions)).

`--infer` alone has no naming and no judge, so it adds nothing. Without a judge, name-less candidates are counted but their values are not read, since nothing could accept them: on sources with many columns or with keys that have no index, that check used to take most of the run.

Every candidate, whatever its source, is checked against the data and kept only when at least `--threshold` of its distinct values exist in the target key.

A column and a key are compared only when their types give the same graph key: integers with integers, and text, `varchar` and `char(n)` with each other. `char(n)` pads its values with spaces that are not part of the value, so the check compares `char(n)` as text (`'A  '::char(3)` matches `'A'`) and `load` drops the padding from keys and properties. Other types must match exactly; `numeric`, `real` and `double precision` are never keys.

An empty or whitespace-only string is not a value: the check skips it as it skips NULL. Exports often write `''` for "none", and a key column with one `''` would otherwise accept every column that is all `''`.

| Candidate | Found by | Accepted when |
| --- | --- | --- |
| `name_rule` | The column fits a pattern in `naming`, e.g. `cust_no` for `tb_customer.no` under `{table}_{key}` with the alias `cust` | At least `--threshold` (default 95%) of its distinct values exist in the key |
| `value_only` | Same type category and values contained in the key, name unrelated | As above, at least `--min-distinct` (default 3) distinct values, **and** a judge says the columns mean the same thing |
| `llm_proposed` | The LLM reads the table and a catalog of all tables (names, types, keys, comments) | As above, and the proposal's confidence is at least 0.5. The target must be a primary or unique key |
| `vector` | A `value_only` pair scored by a local embedding model (`--vector`) | As above, more similar than the average pair, and the target is not a dense integer key |

Whatever its source, a candidate from a table to itself is rejected when the column equals its own row's key in at least half of the rows where it has a value. Such a column is a second copy of the key (exports often keep one), so all its values are in the key, yet it points at its own row; a parent column points at other rows, except for the occasional root that points at itself.

### Naming conventions

The `naming` section of a spec says how this schema names references. `--llm-naming` writes it, and you can edit it and pass the spec back with `--naming`:

```yaml
naming:
  table_prefixes: [tb_app_, tb_]          # removed from table names: tb_app_project -> project
  column_patterns: ["{table}_id", "{table}_no"]   # {table}: a stem or alias, {key}: the key column
  aliases: {prj: tb_app_project, owner: tb_user}  # abbreviations and singular forms
  by: llm:claude-opus-5-5
```

- Nothing is singularized or abbreviated by code: `customer` for `customers` must be an alias.
- A pattern without `{table}`, such as `{key}`, matches only a key name exactly one table has, so `id` never points at every table with an `id`.
- Patterns and aliases that cannot work on the schema (unknown placeholders, unknown tables) are dropped with a message.
- Each `name_rule` edge records the pattern it fit in its evidence, and `diff` shows a changed `naming` as `(naming)`.
- On a catalog of more than 300 tables, `--llm-naming` sends the full columns of a sample and the names of the rest.

### Schemas that patterns cannot describe

With the naming above, `prj_id -> tb_app_project.project_id` and `owner_no -> tb_user.emp_no` (a unique business key) are found. A pattern cannot describe `(status_grp, status_cd) -> tb_code(grp_cd, cd)` (a composite code table), nor a column whose name shares nothing with its target. `--llm-propose` asks the LLM for relations like these, then the data decides:

```bash
governed-ontology init --schema legacy --graph legacygraph --llm-propose -o ontology.yaml
```

A proposal is rejected when its table or columns do not exist, when the target is not a key, when the types cannot match, or when the values do not fit. An edge to a unique key other than the primary key carries `to_key`, and `load` resolves it through that key:

```yaml
  TB_APP_VM_OWNER_NO:
    kind: edge
    source: {table: tb_app_vm, from: TbAppVm, to: TbUser, from_columns: [vm_id], to_columns: [owner_no], to_key: [emp_no]}
```

The LLM gets schema information only, unless `--llm-samples` is given: then up to five values per column of the table being mapped are sent too.

### Judging name-less candidates (optional)

Containment alone is weak evidence: small integers such as counts or ratings fit many id ranges. In the example, `reviews.written_by` fits both `customers.id` and `reviews.id`. With `--llm`, Claude reads the table and column names, types and comments and decides which, if either, is a reference:

```bash
ant auth login        # or set ANTHROPIC_API_KEY
governed-ontology init --schema shop --graph shopgraph --llm-naming --llm -o ontology.yaml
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

### Vector candidates (no LLM)

When no LLM may see the schema, the name-less candidates have no judge and are all left out. `--vector` decides among them with an embedding model that runs where `init` runs, and makes no LLM call:

```bash
governed-ontology init --schema legacy --graph legacygraph --naming naming.yaml --no-llm-describe --vector -o ontology.yaml
```

For each `value_only` pair (a column whose values sit in a key of a compatible type), both sides are described in two short texts and embedded:

- **name text**: the table name (without a `naming` prefix), the column name and its comment;
- **value text**: up to 200 distinct values of the column: their type, count, length range, the three most common shapes (`AA99` for `AB1234`) and eight samples.

The pair's `similarity` is the mean of the two cosines. A pair becomes a `vector` candidate when all of these hold:

| Rule | Option | Default | Why |
| --- | --- | --- | --- |
| At least `--threshold` of the column's distinct values are in the key | `--threshold` | 0.95 | Containment decides, as for every candidate |
| More similar than the average pair: `z`, the distance from the mean similarity of all scored pairs in standard deviations | `--vector-min-z` | 0 | Models put similarities on different scales; `z` does not depend on the scale. With fewer than 10 pairs there is no floor |
| The column has enough distinct values | `--vector-min-distinct` | 1 | A code column with one value can be a real reference; its evidence shows `values_checked: 1` |
| An integer key does not fill most of its range: distinct keys / (max − min + 1) below the option | `--vector-max-density` | 0.5 | A serial id holds every small number, so a count, a length or a page number is contained in it by construction |

When one column fits several keys, the most similar one is kept; a `name_rule` or `llm_proposed` candidate for the same column wins over it. Pairs that fail a vector rule stay `value_only` and still go to the judge when `--llm` is also on. The edge records the evidence:

```yaml
    inferred: {method: vector, inclusion: 1.0, values_checked: 81, similarity: 0.8412, name_similarity: 0.7301,
               value_similarity: 0.9523, embedder: hash, z: 1.84}
```

Like every inferred edge it is marked `[INFERRED]` and reaches the graph only in a version a person approves.

| `--vector-model` | Runs | Install |
| --- | --- | --- |
| `hash` (default) | Built in: hashed character 3-grams. Deterministic, no download. Sees shared spellings and value shapes, not meaning | Nothing |
| `st:<model or path>`, e.g. `st:intfloat/multilingual-e5-small` | sentence-transformers on this machine, on a GPU when there is one | `pip install sentence-transformers` |
| `http://host:port[#model]` | An OpenAI-compatible `/v1/embeddings` server you run, such as text-embeddings-inference on a GPU host | Nothing |

Without a judge, `init` does not read the values of name-less candidates; `--vector` reads them, so it costs the value check of every such pair (on a 33-table source, about 90 s instead of 2 s).

The value text contains sample values. With `hash` and `st:` they never leave the machine. With `http` they go to that server: point it only at a server you run, not at a third-party API, when the data is private. Texts and vectors are kept in memory for the run and not stored.

What it does not do: it cannot find a relation that no column holds, the target must be a primary or unique key, and it compares single columns only. The dense-key rule also drops real references to serial ids; name them with a naming pattern, or raise `--vector-max-density` and review the extra candidates.

Measured on a private legacy PostgreSQL dataset with no LLM, the generic naming file `{key}` found 5 of 11 relations and `{key}` with `--vector` found 10 of 11 (all 11 at `--threshold 0.8`), and on a private MariaDB dataset 21 of 26 against 0, with no vector edge wrong; see the [comparison](comparison-auto-ontology.md#private-datasets).

## Meaning and terms

A label can say what it means, and a spec can define the business terms people use when they ask questions of the graph. Agents read both through `labels` and `terms`. `demos/shop/ontology.yaml` has both.

```yaml
labels:
  Orders:
    # kind, source, readers, properties as before
    meaning:
      description: One order a customer placed
      synonyms: [purchase]
      properties:
        amount: Amount paid, tax included
        status: placed, shipped or cancelled
      by: comment+llm:claude-opus-5-5
terms:
  monthly_revenue:
    name: Monthly revenue
    definition: Sum of amount over Orders that are not cancelled, per calendar month
    expr: sum(amount) FILTER (WHERE status <> 'cancelled') GROUP BY date_trunc('month', ordered_at)
    labels: [Orders]
    synonyms: [revenue per month]
```

- `governed-ontology init` drafts them by default. Column comments become property descriptions first; the model, when [one is configured](#which-model-writes-the-descriptions), fills the rest, 30 tables per call, then proposes terms in one more call. `--llm-samples` also sends up to 3 example values per column.
- The model is told, per label, which words name labels that some of its readers may not see, and writes around them; a term names a label only when it reads it, so a term is not narrowed by a passing word. Expressions are openCypher on AGE and SQL on the plain PostgreSQL store.

On the shop example with `claude-sonnet-5-5`, `quickstart` drafted a description for all 8 labels and 7 terms in one run, for instance:

```yaml
Customers:
  meaning:
    description: A registered buyer who purchases from the business.
terms:
  total_units_sold:
    expr: MATCH (o:Orders) RETURN sum(o.quantity)
    labels: [Orders]
```

Each term's expression ran without error as each reader role, and the roles got different terms: finance 5, sales 6, support 1 (`average_product_rating`, the only one whose labels support can all read).
- With `--from-spec`, reviewed meaning and terms are kept and only empty slots are filled. Delete a description to have it drafted again.
- `by` records who wrote a block (`comment`, `llm:<model>`, `human`); nothing reads it to decide anything.
- `expr` is for agents to adapt into a query. The server never runs it.
- Limits: 1,000 characters per description, 2,000 per `expr`, 20 synonyms.

### Which model writes the descriptions

None is required. `init` and `quickstart` use the first of these that is set up:

| Set | What writes them |
| --- | --- |
| `ONTOLOGY_LLM_ENDPOINT` and `ONTOLOGY_LLM_MODEL`, plus `ONTOLOGY_LLM_API_KEY` if the server wants one | Any OpenAI-compatible chat completions endpoint: a hosted provider, or one you run yourself with vLLM, Ollama and the like |
| `ANTHROPIC_API_KEY`, or `ant auth login` | Claude. `ONTOLOGY_LLM_MODEL` picks another Claude model |
| Neither | No model. Column comments are used, one line says so, and the graph is built |

```bash
export ONTOLOGY_LLM_ENDPOINT=http://localhost:11434/v1   # Ollama on this machine
export ONTOLOGY_LLM_MODEL=qwen3:8b
governed-ontology quickstart --dsn postgresql://... --schema public --graph mygraph
```

- The options `--llm-endpoint`, `--llm-model` and `--llm-api-key` do the same. Prefer the variable for the key: other users of a machine can see command lines.
- The endpoint gets what Claude would get: names, types, keys and comments, and example values only with `--llm-samples`. A server that does not know `response_format` is asked again with the JSON schema in the prompt only. Redirects are not followed, so the key goes only to the address you gave.
- Read what it wrote before others rely on it, small models above all: in a try with a 3B model the label descriptions were right, and the one business term it drafted multiplied a date by a fee.
- A configured model that fails stops the command, and nothing is written. `--no-llm-describe` skips the drafts, comments too.

**Or let your own agent write them.** Start the graph's MCP server with `--allow-propose` and ask, in Claude Code for instance: "fill in the descriptions for mygraph". The agent calls `missing_descriptions`, reads a few rows, and sends its text with `propose_descriptions`. The server also offers this as a prompt, `fill_in_descriptions`.

- It can only propose. The text becomes a new version in review; readers see it after an approver runs `ontology approve` and the owner runs `apply`. Run `load` after that: until then `status` reports the graph as stale, because its rows were loaded under the version before. Whoever proposed cannot approve.
- It works as the agent's role, so connect it as one that reads many labels, and once more as another role for the rest; `quickstart` prints how many each reader reads. Only labels that role may read are listed and accepted, only empty slots are filled, and nothing else in the spec changes. The role does not get to read the spec. Text that names a label its readers may not see is refused.
- `ontology show --graph mygraph --version 2` prints the proposed version, and `-o mygraph.yaml` brings your file up to date with it.
- After an upgrade, run `ontology install` once more to add the database function this uses.

**Who sees what.** Meaning is part of the label, so a role gets a label's description only when it can read the label. A term is listed only to roles that can read every label in its `labels`. Both are filtered by functions in the database, as label shapes are. A term whose key or text names a label it does not list would show that name to roles that cannot read it, so the spec refuses it: add the label to `labels`. A label's meaning may name only the label itself and, for an edge, its two ends; `--llm-describe` leaves a drafted sentence out when it names any other label. Label names match in their exact case, table names in any case. `diff` marks a term whose `labels` shrink as widening access, because more roles will see it; renaming one of its labels or reordering them is not a change.

### Rules and metrics

Terms are prose for agents to adapt. When teams must agree on exactly what counts, define it as a rule and a metric: the server checks them before approval, versions them with the spec, and computes them as the caller.

```yaml
rules:
  paid:
    label: Invoices
    field: status
    operator: eq          # eq ne lt le gt ge in not_in is_null not_null
    value: paid
  paid_large:
    label: Invoices
    all: [paid, large]    # every listed rule must hold; cycles are refused
metrics:
  paid_revenue:
    label: Invoices
    aggregate: sum        # count count_distinct sum avg min max
    field: amount
    filter_rule: paid
    group_by: [currency]
    unit_field: currency  # must be in group_by: amounts in different currencies are never added
    time_field: paid_at   # since and until filter on it
  monthly_paid:
    label: Invoices
    aggregate: sum
    field: amount
    filter_rule: paid
    group_by: [currency]
    unit_field: currency
    time_field: paid_at
    time_grain: month     # day week month quarter year: one group per period
  paid_by_tier:
    label: Invoices
    aggregate: sum
    field: amount
    filter_rule: [paid, gold]        # one rule or a list; each on a label of the path
    via: [BILLED_TO]                 # edges to follow from Invoices, at most 3
    group_by: [currency, Accounts.tier]
    unit_field: currency
  paid_share:
    derived: {op: ratio, of: [paid_revenue, revenue_all]}   # ratio, difference: two metrics
  paid_growth:
    derived: {op: growth, of: [monthly_paid]}               # change, growth: one metric with time_grain
```

- **Drafted by `init`**: with Claude (the default), `init` and `quickstart` also draft rules, metrics and derived metrics after the terms. Each draft is kept only when the spec still validates with it, and every one left out is named in a note with the reason. Kept drafts carry `by: llm:<model>` and go through review and approval like any other change; with `--from-spec`, existing rules and metrics are kept and not drafted again. On the shop example with `claude-sonnet-5-5`, one run drafted 2 rules and 10 metrics (one along an edge, three derived), all of which validated, and each of the 18 metric and role pairs computed without error: finance saw 6 metrics, sales 8, support 4.
- **Checked before approval**: labels and properties exist, operators and values fit (`in` takes a non-empty list, `is_null` no value), a rule's `all` and a metric's `filter_rule` stay on the same label, no cycles, `sum`/`avg`/`min`/`max` name a field, and `unit_field` is grouped. A description may not name another label.
- **Versioned**: `diff` lists added, removed and changed rules and metrics; they are part of the spec digest that approvers approve, so rollback restores them too. `impact` follows a column into the rules and metrics that read it.
- **Who sees what**: the MCP tool `definitions` lists a rule or metric only to roles that can read its label, through a database function as `terms` is.
- **Computed as the caller**: the MCP tool `metric` runs the aggregate as Cypher on AGE and SQL on the plain store, as the caller's role, at `as_of`, within `since`/`until` on `time_field` (ISO text, compared as text). Each group returns `value`, `rows`, and `null_rows`: rows without the field, which the aggregate leaves out. A group with no value returns `null`, not 0. `sum`, `avg`, `min` and `max` read numbers.
- **Along edges**: `via` follows edges from the metric's label, in either direction, visiting each label once. Rules and `Label.property` groups may then use the labels it reaches. A row counts only when the caller can see its whole path (each edge and each label reached), so a role never groups by a value it cannot read; this can make the total smaller than the same metric without `via`. Each row of the metric's label counts once per group, however many paths reach it. The metric is listed only to roles that can read every label and edge on its path.
- **Derived metrics**: `ratio` and `difference` combine two metrics per group; both must group the same way (`group_by`, `time_grain`) and share `unit_field`. `change` (this period minus the one before) and `growth` (that change over the one before) compare each period of one metric with the period before it, in the same group. Each row carries the `inputs` it was computed from. A group with no rows in an input counts as 0 for `count` and `count_distinct`, and as no value otherwise; dividing by 0 or a missing value gives `null`. `change` and `growth` read whole periods, so `since` and `until` widen to period boundaries, and the period just before the window is read to compare its first period. A derived metric is listed only to roles that may see every metric it is derived from, and derives only from metrics with a label.
- **Periods**: with `time_grain`, each row's group gets `period`, the first day of its period as `YYYY-MM-DD` (weeks start on Monday), and rows come in period order. Dates are cut as written in the graph, in the time zone the loader wrote them in. Rows without a readable date are left out of every period and counted in `no_time_rows`.
- **Three ways in, one answer**: MCP `metric`, REST `POST /v1/metric` and the CLI return the same result for the same role.

```bash
governed-ontology metric --list --dsn "$READER_DSN" --graph billgraph
governed-ontology metric paid_revenue --dsn "$READER_DSN" --graph billgraph --since 2026-01-01 --until 2026-02-01
```

## MariaDB and MySQL sources

The source can be MariaDB or MySQL; the graph and its governance stay in PostgreSQL (or Neo4j). Install the driver extra and give `--source` a `mysql://` (or `mariadb://`) DSN:

```bash
pip install 'governed-ontology[mariadb]'           # PyMySQL, pure Python
export ONTOLOGY_SOURCE_DSN='mysql://loader:...@db:3306/shop'   # or MYSQL_PWD for the password
governed-ontology init --graph shopgraph --no-llm-describe -o ontology.yaml   # --schema: the DSN's database
governed-ontology init --schema shop --schema ref --graph shopgraph -o ontology.yaml   # several databases
```

DSN options: `ssl=true` (encrypted, server certificate not checked, as libpq's `sslmode=require`), `ssl_ca=/path` (checked against that CA), `ssl_cert`, `ssl_key`, `connect_timeout`, `unix_socket`.

What changes from a PostgreSQL source:

| | PostgreSQL | MariaDB, MySQL |
| --- | --- | --- |
| Schema | `--schema`, default `public` | a database; default the DSN's |
| Keys | primary, foreign and unique keys from `pg_catalog` | the same from `information_schema` (`KEY_COLUMN_USAGE`, `STATISTICS`); prefix indexes are not keys |
| Readers | every grantee of `SELECT` on the table, except its owner | users and roles with `SELECT` on the table or its whole database in `mysql.tables_priv` and `mysql.db`, without their host, except the login itself; global privileges are left out, as superusers are on PostgreSQL |
| Column-only readers | warned, not mapped | the same, from `mysql.columns_priv` |
| Types | as they are | stored under PostgreSQL names, so type families work the same: `varchar(n)` is `character varying(n)`, `char(n)` is `character(n)`, `tinyint(1)` is `boolean`, `datetime` and `timestamp` are `timestamp without time zone`, `bigint unsigned` is `numeric(20,0)`, binary types are not compared |
| Relation checks | `=` | `=` plus `BINARY`: the default collations ignore case and trailing spaces, graph keys do not, so `ab` never counts as found in `AB` |
| Time | as stored | the session runs in UTC, so `timestamp` columns read as UTC; `valid_from` reads `datetime` as UTC |

**The login needs to read the grant tables.** MariaDB and MySQL show other logins' grants only in the `mysql` schema:

```sql
GRANT SELECT ON shop.* TO 'loader'@'%';
GRANT SELECT ON mysql.tables_priv TO 'loader'@'%';
GRANT SELECT ON mysql.db TO 'loader'@'%';
GRANT SELECT ON mysql.columns_priv TO 'loader'@'%';
```

Without those three, `init` warns that readers are incomplete, `grants` reports the spec's readers as "not confirmed" instead of lost, and `load` does not revoke anything on the strength of grants it could not see.

Readers are PostgreSQL roles in the graph database: create a role for each MariaDB user or role that should read the graph (`alice` for `'alice'@'%'`). `simulate` reads both specs from one `START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY`.

## Without AGE (plain PostgreSQL)

The graph can live in plain PostgreSQL tables, with no extension: for managed services where AGE cannot be installed, or when you would rather not run one. Every command works the same way. Only the query language changes: read-only SQL instead of Cypher.

**Which store a graph uses.** A graph that exists keeps its store. A new graph goes to AGE when the database has the `age` extension, and to plain PostgreSQL otherwise. To choose, set `store` in the spec; it is part of what approvers approve.

```yaml
graph: shopgraph
version: 1
store: postgres      # or age; leave it out to follow the database
```

**What it looks like.** The graph is a schema named after it. Each label is a table with `id` (bigint) and `properties` (jsonb); an edge table adds `start_id` and `end_id`. Every vertex table inherits `_vertex` and every edge table inherits `_edge`, so one query reads all of them, as `MATCH (n)` does on AGE:

```sql
SET ROLE sales_north;
SELECT properties->>'name' FROM shopgraph."Customers";                 -- MATCH (c:Customers) RETURN c.name
SELECT c.relname, count(*) FROM shopgraph._vertex v
  JOIN pg_class c ON c.oid = v.tableoid GROUP BY 1;                     -- vertices this role sees, per label
SELECT o.properties->>'id', c.properties->>'name'
FROM shopgraph."ORDERS_CUSTOMER" e
JOIN shopgraph."Orders" o ON o.id = e.start_id
JOIN shopgraph."Customers" c ON c.id = e.end_id;                        -- (o:Orders)-[:ORDERS_CUSTOMER]->(c)
SELECT set_config('governed_ontology.as_of', '2026-01-15', false);      -- every query now reads that day
```

**Access is the same.** Label grants, row ACLs, `row_acl.from`, edges hidden with either end, `as_of` and `known_at` are enforced by the same generated row-level security, and `audit` runs the same probes in SQL, including a recursive walk of one to three hops. There is no `vle_roles`: no store cache bypasses row-level security, so recursive SQL is open to every reader and only walks what the reader may see. A spec with `store: postgres` and `vle_roles` is refused.

**For agents and services.** On a graph in this store, `mcp` offers `sql`, `neighbors` and `paths` instead of `query`, and `api` serves them as `POST /v1/sql`, `/v1/neighbors` and `/v1/paths`:

| Tool | What it does |
| --- | --- |
| `sql` | One read-only statement (`SELECT`, `WITH`, `VALUES` or `TABLE`) with the graph's schema on the search path. `as_of`, `known_at`, `max_rows` as for `query` |
| `neighbors` | Edges at a vertex id (`direction` out, in or both, optional `edge_label`) and the vertex at the other end of each |
| `paths` | Simple paths from a vertex along visible edges, 1 to 4 hops (`max_hops`), optionally ending at `end_id`; `direction` out or both |

The statement is sent as a prepared statement, which the server accepts for one statement only, inside a read-only transaction.

**In the dashboard** everything works on this store too. Query and Compare roles take SQL instead of Cypher; in a scenarios file, write `sql` instead of `cypher`.

## Neo4j Enterprise

The graph can live in a Neo4j database, with its access enforced by Neo4j's own privileges. The spec, its approval, the load log and role membership stay in PostgreSQL: the commands take the same `--dsn`, and roles are still PostgreSQL roles.

| Store | Queries | Access enforced by | `as_of`, `known_at` |
| --- | --- | --- | --- |
| Apache AGE | Cypher | PostgreSQL row-level security | Yes |
| Plain PostgreSQL | Read-only SQL, neighbours, paths | PostgreSQL row-level security | Yes |
| Neo4j Enterprise 5.26 | Cypher | Neo4j label and property privileges | Yes: each instant reads a copy of the graph at that instant, built on first use |
| Neo4j Community | Not supported | None: Community has no roles, so it cannot keep readers apart. `apply` refuses it | |

**Neo4j support is Enterprise only.** Neo4j Community Edition has no roles or privileges: every user it has can read and write everything, so it gives no isolation between readers. `apply` checks the edition and stops on Community. Loading into Community works (the tests use it), but nothing in it is governed.

**Setting it up.**

```bash
pip install 'governed-ontology[neo4j]'
export GOVERNED_ONTOLOGY_NEO4J_URI=neo4j+s://graph.example:7687   # TLS; neo4j:// and bolt:// are plain text
export GOVERNED_ONTOLOGY_NEO4J_USER=neo4j GOVERNED_ONTOLOGY_NEO4J_PASSWORD=...
export GOVERNED_ONTOLOGY_NEO4J_DATABASE=neo4j   # one graph per Neo4j database
```

```yaml
graph: shopgraph
version: 1
store: neo4j
```

The Neo4j login needs to manage roles, users and databases and to impersonate users (the built-in `admin` role can). The spec must say `store: neo4j`: `apply` and `load` refuse a graph in Neo4j whose spec does not, so the checks below always run and approvers see the store they approve. Readers' tools find the graph without it, when PostgreSQL has no graph of that name and the Neo4j database holds it; a spec that names another store for such a graph is refused. A graph name may not contain `__` or end in `_` (role names are `go_<graph>__<role>`), and `_json` is a reserved property name.

`apply` replaces each role's privileges one role at a time, outside the PostgreSQL transaction that records the apply. Readers' queries wait while an apply runs, until its transaction commits. If it stops part way or does not commit, they are refused and `audit` fails until the same `apply` is run again and completes (with `--reapply` if the version was already applied); nothing is recorded for the stopped run. The table `governed_ontology.neo4j_grants` records which run wrote the privileges.

**How access is written.** For each PostgreSQL role that reads some label, directly or by inheriting a reader, `apply` writes one Neo4j role and one user, both named `go_<graph>__<role>`. Nobody logs in as that user: queries run in a read session that impersonates it.

- A label the role reads: `GRANT MATCH {*} ON GRAPH db NODES Label`.
- A label with a row ACL: `FOR (n:Label) WHERE n._acl IN [every role it belongs to]`, and `n._acl IS NULL`, as the row policies read a row without `_acl` (the loader leaves it out only where the spec opens a row to every reader, with `if_missing: readers` on the label or on its `row_acl.from` parent). Neo4j checks one property per rule and joins rules only with OR, so membership is resolved in PostgreSQL when `apply` runs. After changing role membership, run `apply --reapply`. Until then a role that gained a membership reads nothing new, and a role that lost one keeps its Neo4j privileges, which `audit` reports as grant drift. The metadata tools (`labels`, `terms`, `definitions`) follow PostgreSQL membership at once, so in that time a role that gained a membership sees a label's shape and terms but none of its rows.
- An edge label the role reads: `GRANT MATCH {*} ON GRAPH db RELATIONSHIPS TYPE`. Neo4j hides a relationship whose other end the role may not see, on every path: labelled and unlabelled matches, variable-length paths and shortest paths.
- Only GRANT. A DENY with a property condition does not apply to a node without that property, so it would let such nodes through; `audit` fails when one exists anywhere in the DBMS.
- A role that is a PostgreSQL superuser or has `BYPASSRLS` reads as the Neo4j login itself, as it reads every row in the other stores.

**History.** A load closes a version by moving it to the label `Label__closed` (a relationship is re-created as `TYPE__closed`), which no role is granted, so the graph's own database shows the current graph. A load's `--as-of` must not be in the future.

**`as_of` and `known_at`.** Neo4j privileges cannot filter by time: a property condition is one literal, fixed when it is granted. Adding a time condition to a reader's Cypher cannot be done for every query. So a query at a past instant reads a *time slice*: a Neo4j database of its own, named `go-at.<graph hash>.<key>`, that holds the versions valid at that instant (as known at `known_at`, with the same rules as the row policies) under their current label names, with every reader's privileges copied from the graph's database, less the labels it could not read then. Where a row's `_acl` was another one then, the slice holds both values and only a role that belongs to both reads the row, as in the other stores: Brook, moved from the south to the north in February, is visible to `sales_north` now but not `as_of` January.

- The first query at an instant builds its slice. It finds the instant's bounds, creates a database and copies the rows valid then, so its cost grows with the size of the graph, and the total with the number of instants queried. Later queries at an instant that shares the slice only find the bounds. Every instant that selects the same versions shares one slice, so all instants between two loads use the same one. An instant at or after the last change reads the graph's own database, with no slice.
- `tag` builds the slice of its instant at once and keeps it outside the limit on slices, so each tag costs one database. After a load or a prune it is built again by the first query.
- A load changes the key, so later queries build a new slice. `apply` drops every slice of the graph, as their privileges were copied from the old ones. More than `GOVERNED_ONTOLOGY_NEO4J_SLICES` slices per graph (default 4): the oldest are dropped. A query whose slice is dropped while it runs builds it again.
- A query at a past instant waits for a load in progress, and a load waits for a slice being built.
- Needs Enterprise Edition (Community has one database) and a Neo4j login that may create and drop databases (the built-in `admin` role can). `audit --as-of` runs its probes in the slice.

**`renamed_from`.** `apply` records the renames on the graph's marker node, with the version, before it moves a row. Each rename moves the current and the closed versions in batches. If the apply stops part way, readers are refused (as for any unfinished apply), and so are loads and the grants that follow source revokes: a load with the old spec would write the old label again and retire the renamed one. Running `apply` again finishes every recorded rename, however much was moved, and then commits. A rename is refused when both names hold rows, so two labels' rows are never merged.

**`snapshot`.** `snapshot --target NAME` creates a Neo4j database `NAME` holding graph `NAME`: the versions valid at `--as-of`, without the validity window and with `_snapshot_of`, as on AGE, and privileges compiled from the spec for that graph (`go_NAME__<role>`). `NAME` must be 3 to 63 lower case letters and digits, as it names both a database and a graph. Read it with `GOVERNED_ONTOLOGY_NEO4J_DATABASE=NAME`.

**`prune`, `simulate`, metrics.** `prune` deletes the closed versions no kept instant needs, and edges into them, in one Neo4j transaction under the load lock, and records the run in `governed_ontology.prune_log`. `simulate` applies both specs to throwaway graphs in the plain PostgreSQL store, which rolls back: Neo4j is not touched, and membership is read now, as the next `apply` compiles it. A metric reads, as the caller, the rows of its label and of the labels on its `via` path (Neo4j's privileges decide which, and `as_of` reads the slice), copies them into temporary tables shaped as the plain store's, and runs the same SQL; its cost grows with those labels' readable rows.

**Not in this store.** The `sql`, `neighbors` and `paths` tools, which are written for the plain store's tables (Cypher's own paths do the same here), and row ACLs on edge labels (Neo4j 5.26 has no property privileges on relationships; edges already hide with either end). Names starting with `_` or ending in `__closed` are reserved for labels.

**Testing.** CI runs the Neo4j tests on Community: loading, history, read-only queries, `prune`, metrics, `simulate`, and the refusal to apply and to read a time slice. The Enterprise tests run only where someone accepts Neo4j's licence for them: `GOVERNED_ONTOLOGY_NEO4J_EE_IMAGE=neo4j:5.26-enterprise GOVERNED_ONTOLOGY_NEO4J_LICENSE=eval uv run pytest tests/test_neo4j.py`.

## Memgraph Enterprise

The graph can also live in Memgraph, with its access enforced by Memgraph's label privileges. It works like the [neo4j store](#neo4j-enterprise): the spec, its approval, the load log and role membership stay in PostgreSQL, a load moves closed versions to `Label__closed`, readers see the current graph only, and queries impersonate one user per reading PostgreSQL role.

| Store | Queries | Access enforced by | Row ACL | `as_of`, `known_at` |
| --- | --- | --- | --- | --- |
| Memgraph Enterprise (3.15) | Cypher, no `CALL` | Memgraph label and edge type privileges. Not measured by this project; `apply` probes every reader before its privileges are used | No: refused in the spec | No: the current graph only |
| Memgraph Community | Not supported | None: Community has users but no privileges and no impersonation. `apply` refuses it | | |

**Memgraph support is Enterprise only, and its access control is not measured here.** Every privilege command, and impersonation, needs a Memgraph Enterprise licence key; on Community they fail with `requires an enterprise, ai_platform, or oem license` (measured on 3.15.0). This project has no licence key, and the Enterprise licence terms forbid publishing the results of evaluating it without Memgraph's written consent, so whether Memgraph hides a node on every path (unlabelled matches, edge ends, variable-length and BFS paths, indexes, MAGE procedures) was not measured, as it was for Neo4j. Instead `apply` measures it on your own instance each time: after writing the privileges it probes the graph as every reader and as a user with no grant (each label, `MATCH (n)`, every edge, `[*1..3]`, `[*BFS ..3]`) and compares what comes back with the spec. If a reader sees anything the spec does not give it, or a probe is refused, `apply` fails and readers stay refused, as after an apply that did not complete. Run `audit` after each load for the same probes on the data you loaded. The privilege commands themselves parse on Memgraph 3.15.

**Setting it up.**

```bash
pip install 'governed-ontology[memgraph]'
export GOVERNED_ONTOLOGY_MEMGRAPH_URI=bolt+s://graph.example:7687   # TLS; bolt:// is plain text
export GOVERNED_ONTOLOGY_MEMGRAPH_USER=admin GOVERNED_ONTOLOGY_MEMGRAPH_PASSWORD=...
export GOVERNED_ONTOLOGY_MEMGRAPH_DATABASE=memgraph   # one graph per Memgraph database
```

```yaml
graph: shopgraph
version: 1
store: memgraph
```

The Memgraph login needs to manage users and privileges and to impersonate users (the first user, which Memgraph Enterprise gives the built-in `admin` role, can). The spec must say `store: memgraph`; the same names are reserved as in the neo4j store. A graph in neither PostgreSQL store is looked for in Neo4j, then in Memgraph, when their URIs are set.

**How access is written.** For each PostgreSQL role that reads some label, directly or by inheriting a reader, `apply` drops and creates one Memgraph user `go_<graph>__<role>` with a random password and grants it, directly:

- `GRANT DATABASE db` and `GRANT MATCH`: the only clause privilege, so no `CREATE`, `SET`, `DELETE` or `MERGE`.
- A label the role reads: `GRANT READ ON NODES CONTAINING LABELS :Label MATCHING EXACTLY`, and `READ {*}` on its properties. `MATCHING EXACTLY` leaves out a node that has any other label too.
- An edge label the role reads: `GRANT READ ON EDGES OF TYPE :TYPE`, and `READ {*}` on its properties.
- Only GRANT, never a global `*` rule. A node or edge that no rule matches is hidden by Memgraph's default deny, which is what hides `Label__closed` versions and the marker node.

The login is granted `IMPERSONATE_USER` on those users. Role membership is resolved in PostgreSQL when `apply` runs, so after changing it run `apply --reapply`; `audit` lists users the spec no longer needs, or readers without a user (it does not compare individual privileges, whose `SHOW PRIVILEGES` rows were not verified; its probes find a privilege added by hand that shows a reader too much). Memgraph applies changed privileges to a connection only after it reconnects, so each apply's privileges are read on new connections.

**Row ACLs are refused.** Memgraph's privileges name labels, edge types and property names, never a property's value, so a spec with `row_acl` on any label is refused for this store. Put rows with different readers under different labels instead.

**Reads.** Memgraph ran a `CREATE` sent in a read session when it was not inside an explicit transaction (measured on 3.15.0). So every query runs inside an explicit read transaction that is always rolled back, where Memgraph refuses writes (`Accessor type READ and query type WRITE are misaligned`), and `CALL` is refused: a procedure may act outside the transaction, and whether Memgraph applies label privileges inside MAGE procedures is not verified.

**Not yet in this store.** `as_of` and `known_at`, `snapshot`, `prune`, `simulate`, `renamed_from`, metrics, the `sql`, `neighbors` and `paths` tools, and row ACLs. The neo4j store's time slices and snapshots are databases of their own with copied privileges, which could not be checked on Memgraph without an Enterprise licence.

**Testing.** CI runs the Memgraph tests and the [memgraph demo](https://github.com/workdd/governed-ontology/tree/main/demos/memgraph) on Community (`memgraph/memgraph:3.15.0`, Business Source License): loading, history, read-only queries, refused procedure calls and the refusal to apply. The Enterprise tests run only with a licence key of your own: `GOVERNED_ONTOLOGY_MEMGRAPH_LICENSE=... GOVERNED_ONTOLOGY_MEMGRAPH_ORGANIZATION=... uv run pytest tests/test_memgraph.py`.

## Commands

An error you can fix, such as a wrong password or a missing right, is printed as one line. `governed-ontology --debug COMMAND`, or `GOVERNED_ONTOLOGY_DEBUG=1`, shows the Python traceback.

| Command | What it does |
| --- | --- |
| `quickstart` | Init, propose, approve as a separate approver role, apply and load in one command, then print a `claude mcp add` command for the reader role with the most labels. A schema with no table to read, or a login that lacks a right, stops it before anything is proposed. For trying it on your own data |
| `init` | Draft a spec from a source schema. `--llm-naming` or `--naming` adds relations whose names fit the schema's conventions, `--llm` lets Claude judge name-less ones, `--llm-propose` lets Claude propose them. `--from-spec` keeps the decisions of a reviewed spec |
| `grants SPEC` | Compare a spec's readers with the source grants. Exit code 1 on drift |
| `diff OLD NEW` | Changes between two specs. Added readers, dropped row ACLs and new trusted roles are flagged `[ACCESS WIDENED]` |
| `policy render SPEC` | Print the access SQL without applying it; `--store postgres` for the plain PostgreSQL store, `--store neo4j` for the Neo4j privileges, `--store memgraph` for the Memgraph ones |
| `ontology install`, `propose`, `approve`, `status`, `show` | Versioned, approved ontology changes. `show` prints a version's spec, `-o FILE` writes it |
| `apply` | Create labels and apply the policy of the newest certified version. It indexes the id columns the policy looks up, unless `--no-indexes`; `--indexes` on an applied version adds missing ones; `--reapply` applies an already-applied version again with the installed release (after upgrading). Refuses a version that keeps a label name holding rows for another table, key or endpoints |
| `load` | Load the source as a new point-in-time version. `--source` (or `ONTOLOGY_SOURCE_DSN`) is always needed: give the `--dsn` address again when the tables are in the same database. Every run is recorded, failed ones too |
| `load-history` | Per graph: schedule, last success, next run, freshness and the latest runs; `--failed`, `--json`. See [Loading on a schedule](#loading-on-a-schedule) |
| `status` | The last load, the applied version and a certified version waiting for `apply`. Exits 1 when the graph is stale: never loaded, last load older than `--max-age` (30m, 6h, 1d, 2w), or a version applied after the last load. `--json` for monitoring |
| `timeline` | The instants that can be read again: loads, approvals and tags. `--since`, `--until`, `--json`. See [past instants](#keeping-and-reading-past-instants) |
| `changes` | Vertices and edges added, removed and changed between two instants: `--from`, `--to` (default: now), `--label`, `--limit`, `--json` |
| `tag` | Name an instant and keep it from `prune` (`--as-of`, `--note`); `--delete`; without a name, list the tags |
| `prune` | Delete past versions no kept instant needs, and edges into them: `--keep-all 7d --keep-daily 90d --keep-monthly forever`, or a cutoff `--before`. Tagged instants and open versions stay. A preview, unless `--yes`. Each run is recorded in `governed_ontology.prune_log` |
| `audit` | Run labeled, unlabeled, edge, variable-length and graph-stats probes as each role against what the approved spec allows, and list grants the spec does not. A throwaway role with no grant of its own is always probed too and must see nothing; it is created and dropped in a rolled-back transaction, and the check is skipped with a note when the login cannot create roles. A role the login cannot switch to is reported as skipped, never as denied. Rows whose ACL column is not kept as a property are reported as unverifiable. Exit code 2 on a leak or a drift |
| `snapshot` | Copy the graph as of one instant into a new graph with the same policy. Later access changes do not reach the copy: see [past instants](#keeping-and-reading-past-instants) |
| `mcp` | Serve the graph to MCP clients over stdio, as the DSN's own role; with `--http --tokens`, to a team, each token as its own role |
| `impact` | What in the spec depends on a source column (`--change customers.email`): properties, keys, edges, row ACLs and those inheriting them, meaning and terms, as a tree or `--json`. Reads the spec and, with `--source`, the source catalog; never rows. Exit 2 for an unknown or ambiguous column |
| `simulate` | Before approving: per role and label, the rows a proposed spec would add or remove (`--spec v2.yaml`, `--role`, `--json`). Applies the approved and proposed specs to throwaway graphs from one source snapshot, reads them as each role, and rolls back. Needs an approver (or superuser); roles it cannot act as are reported as unknown |
| `mcp-token` | Make a key for `mcp --http` and `start --tokens` and append its hash to the token file |
| `api` | Serve a read-only REST API with an OpenAPI document, as the DSN's own role. Beyond loopback it needs a bearer token |
| `start` | The app in your browser, on this machine only: connect to a database, look at its graphs, or build one from your tables after seeing who will read it. With `--tokens`, the app for a team: [each person signs in](#serve-a-team) |
| `dashboard` | Read-only web app on 127.0.0.1 for one graph, and static copies of it: the graph as each role sees it at each instant, what changed, audit, versions, load history, queries |

Every command takes `--dsn` (or `ONTOLOGY_DSN`); `init`, `grants` and `load` also take `--source` (or `ONTOLOGY_SOURCE_DSN`), a PostgreSQL or a [MariaDB/MySQL](#mariadb-and-mysql-sources) DSN.

### Loading on a schedule

governed-ontology does not start loads by itself: cron, a systemd timer, a workflow tool or a Kubernetes CronJob runs `load`. What it does is record every run and show, per graph, whether the schedule holds.

```bash
# cron: every night at 2:00, then check at 3:00 that it ran
0 2 * * * flock -n /tmp/shopgraph.load governed-ontology load --graph shopgraph --scheduled-by "0 2 * * *" --time-zone Asia/Seoul --max-age 26h
0 3 * * * governed-ontology status --graph shopgraph --max-age 1d || alert "shopgraph is stale"
```

`--scheduled-by`, `--time-zone` (default UTC) and `--max-age` schedule nothing. They are recorded with the run, so the dashboard and `load-history` can tell the next run, a missed one and stale data. Without them the loads work the same and only those columns stay empty. Leave `--as-of` out of a repeated load: the database clock is used.

`status` is the check for monitoring: exit code 1 when the last load is too old, and after `apply` until the next load, because the data was loaded under the previous version's labels. When the latest run failed, it also prints why.

```bash
governed-ontology load-history                        # every graph whose loads you may see
governed-ontology load-history --graph shopgraph --failed
# shopgraph: fresh (max age 26h), last success 2026-12-22 02:00:03+0900 (7h 12m ago)
#   schedule 0 2 * * * (Asia/Seoul), next run 2026-12-23 02:00:00+0900
```

**What is recorded.** Every run of the `load` command has a row in `governed_ontology.load_run` from the moment it starts: start, end, result, error, source rows read, versions created and closed, version, who ran it, and whether a schedule (`--scheduled-by`) or a person started it. A failed load is recorded too, as is one whose process was killed (`interrupted`). Two cases leave no row: the graph database could not be reached, and the scheduler never started the command. Recording is best effort and never stops a load: if the database is lost after the load committed, its run stays `interrupted` while `load_log` has the load. Runs without a row show as a missed run, 10 minutes after its time, and as stale data. `load_log` stays as it was: one row per load that committed.

**Who sees it.** An error can name source tables, so runs are shown only to the login that owns the table (the one that loads), superusers, and approvers of the graph's certified version, by row-level security. Readers of the graph see none. Credentials and duplicate key values are left out of the recorded error.

**Size of the interval.** Every load reads the whole source and compares it, and writes only what changed. Loads of one graph wait for each other, so keep the interval longer than a load takes: the dashboard charts that.

#### With Helm

One set of CronJobs per graph, on any store:

```bash
kubectl create secret generic graph-secrets \
  --from-literal=LOAD_DSN=postgresql://graph_owner:...@db/app --from-literal=ONTOLOGY_SOURCE_DSN=postgresql://... \
  --from-literal=GOVERNED_ONTOLOGY_NEO4J_USER=neo4j --from-literal=GOVERNED_ONTOLOGY_NEO4J_PASSWORD=...
```

```yaml
# values.yaml
existingSecret: graph-secrets
timeZone: Asia/Seoul            # for every schedule; default: the cluster's, UTC on most
load: {enabled: true}
status: {enabled: true}         # fails its Job when a graph is stale, for Job alerts
graphs:
  - name: shopgraph             # AGE or plain PostgreSQL: nothing more to set
    load: {schedule: "0 * * * *", maxAge: 2h}
    status: {schedule: "30 * * * *", maxAge: 2h}
  - name: supplygraph           # store: neo4j
    load: {schedule: "0 2 * * *", maxAge: 26h}
    neo4j: {uri: "neo4j+s://graph.example:7687", database: supply}
  - name: partsgraph            # store: memgraph
    load: {schedule: "30 3 * * 0", maxAge: 8d}
    status: {schedule: "0 6 * * 0", maxAge: 1d}
    memgraph: {uri: "bolt+s://graph.example:7687"}
    existingSecret: parts-secrets   # its own DSNs, GOVERNED_ONTOLOGY_MEMGRAPH_USER and _PASSWORD
```

```bash
helm install graphs charts/governed-ontology -f values.yaml --set api.enabled=false
```

What an entry leaves out comes from the chart's values of the same name. For a single graph, leave `graphs` empty and set `graph`, `load.schedule` and, for Neo4j or Memgraph, `neo4j.uri` or `memgraph.uri`. The CronJobs do not overlap (`concurrencyPolicy: Forbid`) and pass their schedule and `maxAge` to `load`. `load.maxAge` defaults to `status.maxAge` when `status` is on. Give it the interval plus the time a load takes, or the graph shows as stale while each load runs.

#### Without Helm

A systemd timer, enabled with `systemctl enable --now shopgraph-load.timer`:

```ini
# /etc/systemd/system/shopgraph-load.service
[Service]
Type=oneshot
# ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN; for Neo4j also GOVERNED_ONTOLOGY_NEO4J_URI, _USER, _PASSWORD
EnvironmentFile=/etc/governed-ontology/shopgraph.env
ExecStart=/usr/local/bin/governed-ontology load --graph shopgraph --scheduled-by "0 2 * * *" --max-age 26h

# /etc/systemd/system/shopgraph-load.timer
[Timer]
OnCalendar=*-*-* 02:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

A CronJob of your own:

```yaml
apiVersion: batch/v1
kind: CronJob
metadata: {name: shopgraph-load}
spec:
  schedule: "0 2 * * *"
  timeZone: Asia/Seoul
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 1
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: load
              image: ghcr.io/workdd/governed-ontology:0.20.2
              args: [load, --graph, shopgraph, --scheduled-by, "0 2 * * *", --time-zone, Asia/Seoul, --max-age, 26h]
              envFrom: [{secretRef: {name: shopgraph-load}}]   # ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN, GOVERNED_ONTOLOGY_NEO4J_*
```

**Before you change the source.** `governed-ontology impact --graph shopgraph --change customers.region` lists what depends on the column, with the reason for each step: here the row ACL of `Customers`, and any label that inherits it. Queries outside the spec are not tracked, and the report says so.

**Schema changes in the source.** Each `load` first checks that every table and column the applied spec reads still exists. If one is gone (dropped or renamed), it loads nothing and lists what is missing; re-draft with `init --from-spec <reviewed spec>`, then propose, approve and apply. A table or column no label reads and `exclude` does not name is loaded as before and reported as a note, so a new column holding personal data is noticed, not copied.

**Revoked in the source, revoked in the graph.** Each `load` compares the applied readers with the source tables' `SELECT` grants first. A reader that lost `SELECT` on a label's source table loses `SELECT` on the label at once, and `load` says so; record it by proposing a version without that reader. A role that gained `SELECT` in the source is only reported: adding a reader widens access, so it goes through a proposal and approval. `audit` then shows the revoked reader as over-blocked, not as a leak.

### Keeping and reading past instants

When the source keeps changing and you do not know which day you will need later, load it on a schedule. Every load is an instant you can read again, until you prune it.

```bash
governed-ontology timeline --graph shopgraph                           # loads, approvals and tags, newest first
governed-ontology tag january-close --graph shopgraph --as-of 2026-01-31 --note "month-end report"
governed-ontology changes --graph shopgraph --from january-close --to 2026-04-01   # what was added, removed and changed; --to defaults to now
governed-ontology metric METRIC --graph shopgraph --as-of january-close  # a date or a tag
governed-ontology snapshot --graph shopgraph --as-of 2026-01-31 --target shopgraph_jan   # a separate copy, which prune does not touch
governed-ontology prune --graph shopgraph --keep-all 7d --keep-daily 90d --keep-monthly forever   # a preview; --yes deletes
```

**The timeline** lists every instant to go back to: each load, each approved and applied version, and the tags people gave. It is in the CLI (`timeline`, with `--json`), the MCP tool `timeline`, REST `GET /v1/timeline` and at the bottom of the dashboard, where moving the handle draws the graph of that instant as the role in View as could see it. A reader of at least one label sees the list without the names of people. To read an instant, pass its `as_of`, or a tag's name, to the MCP and REST tools and to the CLI's `--as-of`; in SQL, set `governed_ontology.as_of` to the time.

**A tag names an instant and pins it.** `prune` keeps every version valid then. The login that loads and the graph's approvers make and delete tags; a tag cannot be moved, only deleted and made again. Without `--as-of` it takes the last load's instant. Nothing is copied: the tag only keeps rows from being deleted.

**What changed between two instants.** `changes` lists vertices and edges added, removed and changed, with the old and new value of each property, and counts them per label. It is also the MCP tool `changes`, REST `GET /v1/changes?from=...&to=...`, and Compare on the dashboard's timeline.

- Each instant is read under its own access, so the result is the role's view: a customer who moved into your region is added, and nothing says where it was before. A label you could not read at one of the two is named under `not_compared` instead of looking all new.
- An edge is its two ends. An order that goes to another customer loses one edge and gains one. An edge that only follows a new version of its end is not a change.
- Values between the two instants are not shown: a row that changed and changed back is not listed. `diff` compares versions of the ontology, not of the data.

**The load interval is the resolution.** Between two loads, `as_of` shows what the earlier load read. A value that changed and changed back in between was never read, so it is lost. With hourly loads you can go back to any hour, not to any minute. `valid_from` on a label dates the last change before each load by the source's own column, but earlier changes in the same interval are still lost, and a deleted row ends at the load.

**What it costs.** A load writes only new, changed and removed rows, plus the edges of every changed vertex, because an edge points at one version of each end. Measured on a synthetic shop of 480,500 vertices and edges, on AGE (133 MB) and on plain PostgreSQL (128 MB):

| Change between two loads | Growth of the graph, AGE | Plain PostgreSQL |
| --- | --- | --- |
| None | 0 MB | 0.03 MB |
| 1% of orders, payments and reviews | 1.7 MB (1.3%) | 1.7 MB (1.3%) |
| 1% of customers | 0.45 MB (0.3%) | 0.44 MB (0.3%) |
| All 500 products, which 130,000 edges point at | 48 MB (36%) | 45 MB (35%) |

So keep a column that changes on every load, such as a counter or a last-seen time, out of the `properties` of a label many edges point at.

**What to keep.** `prune` deletes past versions, by a policy or by a cutoff. Without `--yes` it only shows which loads stay, which could no longer be read whole, and how many versions would go.

| Option | Keeps |
| --- | --- |
| `--keep-all 7d` | Every load of the last 7 days |
| `--keep-daily 90d` | Of older ones, the last load of each day, up to 90 days back |
| `--keep-monthly forever` | Of older ones, the last load of each month; a duration such as `1500d` ends that too |
| `--before 2025-01-01` | Instead of the three above: everything from that instant on |
| Always | Tagged instants, the last load and every current row |

`--time-zone Asia/Seoul` says where a day and a month start (default UTC). A kept load is kept with the time until the next load. Run it on a schedule, after loads: with the Helm chart, `prune.enabled`; its durations are `prune.keepAll`, `keepDaily` and `keepMonthly`.

**After a prune.** An instant that lost rows is marked thinned in the timeline. MCP and REST answers there carry a `warning` with the nearest loads that can be read whole; `neighbors`, whose answer is a list, refuses, and so does `snapshot`. SQL sent to the database directly gets no warning. `status` says how many loads are affected. PostgreSQL reuses the freed space, and returns it to the disk only after `VACUUM FULL`.

**Who may read the past.** A past row is shown only when access allowed it then and allows it now:

| | Then | Now |
| --- | --- | --- |
| Label | The readers in the version that instant was loaded under | Today's grants |
| Row ACL | The value the row's version had | The value of the row's latest version; for a deleted row, the last it had |
| Role membership | Not kept by PostgreSQL: today's is used | Today's |

So a customer who moved from the north to the south in February is, as of January, visible to neither region's team, only to a role in both regions. A reader added to a label in March does not read February. `known_at` follows the same rule, and `audit --as-of` checks it against the rows and the approved versions.

Until 0.17.0 a past row needed today's label grant and only the row ACL of then: the north team kept seeing that customer in January's graph, and a new reader saw a label's whole past. Access taken away was thus still open in the past. After upgrading, run `apply --reapply` once per graph: it replaces the policies and works out both parts for the loads you already have. There is no setting to go back. To let someone read rows that moved, give them both row roles.

**A snapshot does not follow later access changes.** It is a graph of its own, with the access of then and of the day it was made. A reader you later drop from the graph still reads the snapshot, until you revoke it there or drop the copy.

## Dashboard

```bash
governed-ontology start                                                # asks for the connection in the browser
governed-ontology dashboard --dsn "$ONTOLOGY_DSN" --graph shopgraph   # one graph, for scripts: http://127.0.0.1:8765
```

Both show the same app, on this machine only. Every number is queried as a database role. `start` can also change the connection, switch between graphs and build one; `dashboard` only reads, asks for no link, and writes static copies.

### Start on your own machine

`governed-ontology start` opens your browser on a link that works once. The browser that opens it gets a session cookie; anything else gets a page that says to use the link. Stop the command to end the session.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/start-connect.png" alt="The connection form: host, port, database, user and password, kept in memory until the command stops" width="100%"></p>

1. **Connect.** Fill in the form, or start with `--dsn` or `ONTOLOGY_DSN`. The password stays in the memory of the command: it is not written to disk, and no page, error or log line repeats it.
2. **Pick a graph.** The only graph of a database opens at once. Click its name at the top to get back to the list.
3. **Or build one.** Pick a schema and see, before anything is made, which roles will read which labels and which logins are in them. *Build graph* then does what `quickstart` does, with exactly what the screen showed. It writes no spec file: `governed-ontology ontology show --graph GRAPH -o GRAPH.yaml` does.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/start-preview.png" alt="Before building: the roles that will read the graph with their logins, and the labels it makes" width="100%"></p>

- Building needs a login that may create a schema and a role (`CREATE` on the database and `CREATEROLE`), or a superuser where Apache AGE is installed. Without those rights the screen shows the command to give to someone who has them.
- When a [model](#which-model-writes-the-descriptions) is set up, a checkbox offers to have it describe the labels. It gets table and column names and comments, no rows.
- `--no-browser` prints the link without opening it. `--port` and `--allowed-host localhost:9000` (behind a port-forward) work as on `dashboard`.
- **In Docker:** `docker compose up` in a clone of the repository runs it with sample data. For your own database, set `ONTOLOGY_DSN`; a database on this machine is at `host.docker.internal`. In your own setup use `start --container` and publish the port on this machine only, as in `-p 127.0.0.1:8765:8765`.

### Serve a team

With `--tokens`, one server opens the same app for many people. Each signs in with a personal key and sees the graph as their own database role, the way that role would see it from its own login.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/team-two-people.png" alt="The same address opened by two people: p_nina sees the northern customers, p_sam the southern ones" width="100%"></p>

1. **Make the roles and the login** as for the [shared MCP server](#one-server-for-a-team-http): one role per person, and one `NOINHERIT` login that holds nothing itself.
2. **Make a key per person.** The token file is the same as for `mcp --http`, so one key can serve both.

   ```bash
   governed-ontology mcp-token --role p_nina --tokens tokens.txt   # prints the key once; stores only its hash
   ```

3. **Start the server** behind a reverse proxy that speaks TLS.

   ```bash
   ONTOLOGY_DSN=postgresql://mcp_gate:...@db/app governed-ontology start --graph shopgraph --tokens tokens.txt \
     --host 0.0.0.0 --port 8765 --public-url https://graph.example.com
   ```

4. **Send each person the address and their key.** They stay signed in for 12 hours, or until they sign out or the server restarts.

- **To take a key away**, delete its line. The sessions it opened end with the next request.
- *View as* offers only the roles a person could switch to with `SET ROLE` from their own role.
- The connection form and Build are off, and the page cannot change anything.
- It works for graphs in PostgreSQL, with or without Apache AGE. For Neo4j and Memgraph it refuses to start.
- The proxy must pass the `Host` header on. A connection pooler between the server and PostgreSQL must pass on startup options; the server refuses to start when it does not.
- On Kubernetes, set `app.enabled` in the [Helm chart](#deploy-container-and-helm).

### The screens

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-explore.png" alt="Explore: the graph sales_all sees, with View as on top, the labels and counts on the right, and a timeline of loads with change bars at the bottom" width="100%"></p>

1. **Pick a role in View as.** The graph redraws in place, so what one role sees and another does not is what appears and disappears.
2. **Move the handle on the timeline**, or press Play. Each dot is a load, each flag a tag, and the bars show how many nodes a load added, removed and changed for that role.
3. **Press Compare** for a second handle. Everything that changed has the same size and the same ring. The sign before the name says what happened: `+` added, `~` changed, with what changed below it, such as `status: open → shipped`, and `−` removed, with a dashed ring. The rest of the graph steps back. The view starts at the changes: **Fit all** shows the whole graph, **Fit changes** goes back. Press `~ 2 changed` to see one kind only.
4. **Click a node** to read why the role may see it (the grant and the row rule), its properties, and its history.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-compare.png" alt="The same graph with order 103 added, order 101 removed and dashed, and two customers with their old and new values, all with the same ring" width="100%"></p>

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-node.png" alt="Customer Cyd selected as sales_south saw it on 1 March: the grant, the row rule on region, the properties and the history" width="100%"></p>

The address holds the role, the instant and the node, so a link opens the same view for anyone who can reach the dashboard.

| Screen | Shows |
| --- | --- |
| Explore | The graph, up to 250 nodes shared between the labels, chosen so that they hang together. Search, or Show its links on a node, reaches the rest. **Model** draws the ontology instead: each label with its count, or locked for this role |
| Compare roles | One query run side by side under several roles, `as_of` and `known_at` values. Each column draws the vertices and edges it can see; what another column sees is dashed, and a label the role is not granted is locked. Rows and the SQL each column ran are folded below |
| Changes | Every vertex and edge added, removed and changed between the two handles, with old and new values, and the rows visible at each load |
| Access | A drawing of who reads what: roles on the left, labels on the right, a line per membership and per grant, dashed with its rule where a row rule applies. Below it, roles by labels with visible row counts; **Check against the rules** runs the audit for every role; then the rules |
| Versions | Status, proposer and approvers of each version, and the changes between two of them |
| Loads | What each load added, changed and removed, per label, as the picked role sees it, and one load drawn on the graph. Below it, every graph of the database whose loads you may see: fresh or stale, last success, schedule, next and missed runs, last result. For the picked graph, how long each run took, the failures with their errors, and the latest runs with rows read and versions written |
| Query | Read-only Cypher, or SQL on the postgres store, as the selected role at the instant on the timeline |

Explore, Compare roles, Changes, Access and Query read as the role you pick, and so do the changes on Loads. Versions and the load runs read as your own login, and say so.

**Known at**, on the timeline, asks what the graph held before a later load corrected it (`known_at`).

**On other stores.** Neo4j shows no bars and no node history, because each past instant there is a copy to build. Memgraph keeps the current graph only, so it has no timeline.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-ontology.png" alt="Model: five labels and four edges with visible counts, Payments locked, and the Customers label with its readers and row rule" width="100%"></p>

**Access.** The lines that lead to the role you pick are highlighted, and a label it has no grant on gets a lock. Click a role to follow it, or a line to see the rows it gives the role and the audit result: matches, leak or over-blocked. The audit reads every row of the labels, so on a large graph the answer takes a while. At a past instant on the timeline a grant is drawn only if it held then and holds now, as queries of the past are answered; role membership is today's. A red line is access the database gives and no reader in the applied version explains. A login that may not read the applied version sees only its own roles and labels.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/access-graph.png" alt="Access: sales_south is in sales, whose lines lead to five labels; the line to Customers says region = south, Payments has a lock, and the panel says 18 rows are visible and match the rules" width="100%"></p>

**Loads: what each load changed.** A column per load, a row per label. The counts are what the role itself reads before and after the load, so a row that comes into its reach counts as added, and a label it cannot read shows no count at all. "n/a" marks a label it could not read at one of the two instants. The number of changed rows stands beside its bar, because a bar of one or two rows is thin. Click a load to draw what changed since the load before it, with the same marks as Compare in Explore. The title names both dates; a failed run is skipped. The two buttons beside the title step to the previous and the next load. Every node has one place in all the loads and the view stays where you put it, so that only what changed differs; an empty place belongs to a node that the role reads in another load. **Diff** marks the changes in one picture. **Side by side** draws the load before on the left and the load you picked on the right, each whole and in its normal colours, with a thin ring and a name on the nodes that differ: a changed node has its old value on the left and its new one on the right. Zoom, move or fit one side and the other follows; on a narrow screen they stand one above the other. To place the nodes the page reads all the loads shown once per role. Above 3,000 nodes it puts them in rows instead of by their links. Point at a row of the list to find its node, or at a node to find its row; click either for the old and new values. A link that carries values, or leads elsewhere now, is marked too, with its old way dashed. Where there is no room for every name, changed nodes get theirs first, and the page says that some are left out. A red ✕ is a failed run, and leads to its error; it shows only if your login may see runs. The newest 24 loads are counted, or as many as fit in 8 seconds. Neo4j and Memgraph show no such counts.

**Loads: the runs.** Green is fresh, red is stale: older than the `--max-age` its loads recorded, or than `dashboard --max-age 1d` where they recorded none. The login that loads and the graph's approvers see runs; other logins see none. The app only reads; it cannot start a load.

See it with sample data on the [live demo](https://workdd.github.io/governed-ontology/demo/#loads).

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/load-changes.png" alt="The Loads screen of the demo: bars per label for twelve monthly loads as sales_all sees them, a failed run in red, and the September load drawn on the graph, with its 24 added, 2 changed and 3 removed rows marked alike and listed beside it" width="100%"></p>

Scenarios come from `--scenarios FILE`, a JSON list of `{title, description, cypher, columns, labels, runs: [{label, role, as_of, known_at}]}` (`sql` in place of `cypher` and `columns` on the postgres store); `labels` names the vertex labels to draw. Without it they are derived from the applied spec and the load log: each reader, each load's valid time, and the graph as it stood before each later load.

To see all of this on the synthetic shop in one command, on a fresh database: `demos/shop/demo.sh`. It applies the shop, prints the business terms each role is given (sales gets `average_rating` and `units_sold`, finance `paid_orders` and `units_sold`, support only `average_rating`), and loads it four times, one change each month (Cyd moves region and Ada orders again in February, Brook's order 101 is deleted in March, Ada is renamed in April), then opens the dashboard with six scenarios: access by role, a region change, one role over four months, a deleted row, a changed property, and the graph as known before each load. The [live demo](https://workdd.github.io/governed-ontology/demo/) is that run.

**Static copy.** `governed-ontology dashboard --graph shopgraph --scenarios FILE --export DIR` writes the app and every answer it asks for as `data/*.json`, and does not start a server. Serve `DIR` from any static host: the app then reads the files instead of the API, View as offers the roles the scenarios use, the timeline the newest 16 loads and approvals and every tag, and queries are fixed. `.github/workflows/pages.yml` builds the demo and publishes it to GitHub Pages this way on every push to main. Loads is exported as those roles see it, so a reader's copy shows no runs; the live demo shows made-up sample runs there instead, and says so. The changes per load are counted from the exported roles' own views. Export only what its viewers may see: the files hold the rows of every exported role.

**View as** switches role with `SET LOCAL ROLE`, which PostgreSQL allows only for roles the login belongs to. A login that is a superuser, has `BYPASSRLS` or owns the tables is not filtered by row-level security, so the app opens as the reader role that sees most; pick your login in View as to see every row of the instant. The audit needs a login that can read all label tables. The names and row counts of loads need `SELECT` on `governed_ontology.load_log`; without it a role sees only when the loads ran. API calls need a header the app sets and a loopback `Host`, so other sites open in the browser cannot read the dashboard.

**Running it in a cluster.** The dashboard binds to 127.0.0.1 even in a pod, so reach it with `kubectl port-forward` (and an ssh tunnel if needed). The `Host` the browser sends must be `127.0.0.1:<port>` or `localhost:<port>` with the dashboard's own port. When a hop uses another local port, add it: `governed-ontology dashboard --graph shopgraph --allowed-host localhost:9000`. Only loopback names are accepted (`127.0.0.1`, `localhost`, `[::1]`), so DNS rebinding stays blocked.

### Demo scenarios

The demo loads the synthetic shop four times, one change each month:

| Load | Change in the source |
| --- | --- |
| 2026-01-01 | first load |
| 2026-02-01 | customer Cyd moves from north to south; Ada places order 103 |
| 2026-03-01 | Brook's order 101 is cancelled: it and its payment are deleted |
| 2026-04-01 | Ada is renamed "Ada L." |

Each scenario runs one query side by side; each column draws what that role, at that time, can see, and faded nodes are what it cannot. Click a picture to open it live. These are the shop's scenarios, [live here](https://workdd.github.io/governed-ontology/demo/shop/). The [live demo](https://workdd.github.io/governed-ontology/demo/) itself shows a larger made-up market over twelve monthly loads, with a short tour. CI rebuilds both on a fresh PostgreSQL with AGE.

**Access.** sales_north and sales_south see the customers of their own region; Orders has no row ACL, so both see every order, but only the edges to customers they may see. finance is granted Orders and Customers, but its row ACL hides every customer and the edges to them. support has no grant on Orders and is denied.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-access.png" alt="Four columns: sales_north sees Ada L., sales_south sees Cyd, finance sees orders but no customers, support is denied Orders" width="100%"></a></p>

**Valid time (`as_of`): a customer changes region.** Cyd moved from the north to the south in February. As of January neither region's team sees Cyd, because a past row needs the access of then and of now; sales_all, in both regions, does. From February Cyd is in sales_south's view.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare?s=1"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-valid-time.png" alt="Four columns: in January sales_north sees Ada, sales_south Brook, sales_all also Cyd in the north; in February sales_south sees Brook and Cyd" width="100%"></a></p>

**Valid time: one role, four months.** sales_south's orders in the middle of each month: Brook's order 101 in January, Cyd's order 102 joins in February, order 101 is gone from March.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare?s=2"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-timeline.png" alt="Four columns, January to April, for sales_south: order 101 and then 102, then only 102" width="100%"></a></p>

**Valid time: a deleted row stays in the past.** Deleting order 101 and its payment from the source closes their versions instead of erasing them: as of February finance still sees both, as of March they are gone.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare?s=3"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-deleted.png" alt="Two columns for finance: in February payments 1000 and 1001 point to orders 100 and 101; in March only 1000 and 100 remain" width="100%"></a></p>

**Valid time: a property changes.** The April load writes a new version of the same customer: as of March the old name answers, as of April the new one.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare?s=4"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-renamed.png" alt="Two columns for sales_north: Ada in March, Ada L. in April, with the same orders" width="100%"></a></p>

**Transaction time (`known_at`).** The same question, sales_north's orders now, as the graph stood before the February load, before the April load, and now. Each column reproduces what a report run at that moment showed.

<p align="center"><a href="https://workdd.github.io/governed-ontology/demo/shop/#compare?s=5"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/dashboard-known-at.png" alt="Three columns: before February sales_north sees Ada's order 100; before April Ada's orders 100 and 103; now the same orders under Ada L." width="100%"></a></p>

## Use it from an agent (MCP)

`governed-ontology mcp` lets Claude Code, Claude Desktop, Cursor or any MCP client read the graph. It logs in with the DSN you give it and never changes role, so the agent sees exactly what that database user sees: ungranted labels raise a permission error, row ACLs and edges with a hidden endpoint are filtered, and `as_of` reads the past. The limit lives in PostgreSQL, not in the prompt: an agent talked into asking for hidden rows gets a permission error or no rows, exactly as that user would.

```bash
pip install governed-ontology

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
| `labels` | Labels this role can read, with properties, edge endpoints, row ACL column and their meaning |
| `terms` | Business terms whose labels this role can all read: name, definition, expression and labels |
| `query` | Read-only Cypher. `columns` names the RETURN items, `as_of` takes an ISO date, `max_rows` caps the result (up to 1000). On a graph in plain PostgreSQL: `sql`, `neighbors` and `paths` instead ([without AGE](#without-age-plain-postgresql)) |
| `versions` | Ontology versions with status, proposer, approvers and apply time. Only the ones this role proposed, approved or may approve: a stored version names labels and readers that a plain reader may not know, so a reader gets an empty list. `timeline` (not on Memgraph) shows every role which versions were applied, and when |
| `timeline` | The instants that can be read again: loads, approved and applied versions, and tags |
| `changes` | Vertices and edges added, removed and changed between two instants, as this role sees them |
| `spec` | A spec version as YAML, the applied one by default |
| `diff` | Changes between two spec versions, with `[ACCESS WIDENED]` flags |
| `missing_descriptions` | Labels this role can read that have no description yet, and their properties without one |
| `propose_descriptions` | Propose text for those empty slots as a new version for review. Only with `--allow-propose` |
| `propose` | Submit a spec for review. Only with `--allow-propose` |

- Give the agent its own login role, as you would a person. A superuser DSN would let it see everything.
- Write clauses are refused, and each query runs in a read-only transaction as a second check.
- Agent skills: copy `skills/governed-ontology-query` (querying over MCP and reading denied or empty results), `skills/governed-ontology-describe` (filling in missing descriptions) and `skills/governed-ontology-build` (draft, review, approval, apply, load, audit and upkeep with the CLI) into `.claude/skills/` of a project, or `~/.claude/skills/`.
- There is no `approve` or `apply` tool. An agent can at most propose; a person in an approver role decides.
- If the database does not answer within 5 seconds at startup, the stdio server starts anyway and lists the tools of every store (`query`, `sql`, `neighbors`, `paths`), so a client or a registry can still see them. Each call then connects again and, while the database is still unreachable, fails with `cannot connect to the database` and what to check; nothing runs without the database. `--http` still refuses to start without it, as it checks the login first.

### One server for a team (HTTP)

With `--http`, one server serves many people, and each reads as their own database role. Give every person (or agent) a role and a bearer token; the server switches to the token's role with `SET ROLE` on each tool call.

```sql
-- one role per person, granted what they may read; one login for the server that holds nothing itself
CREATE ROLE p_nina NOLOGIN IN ROLE sales, region_north;
CREATE ROLE p_olaf NOLOGIN IN ROLE finance;
CREATE ROLE mcp_gate LOGIN NOINHERIT PASSWORD '...';
GRANT p_nina, p_olaf TO mcp_gate;
```

```bash
governed-ontology mcp-token --role p_nina --tokens tokens.txt   # prints the token once; stores only its hash
governed-ontology mcp --graph shopgraph --http --tokens tokens.txt --host 0.0.0.0 --port 8000 \
  --public-url https://graph.example.com
# each person
claude mcp add --transport http shopgraph https://graph.example.com/mcp --header "Authorization: Bearer <token>"
```

- The server refuses to start when its login is a superuser, has `BYPASSRLS`, inherits its roles' grants (it must be `NOINHERIT`), or cannot switch to a role in the token file.
- A request without a known token gets 401. Revoke a token by deleting its line; the file is re-read when it changes.
- Each query runs where PostgreSQL refuses to change role until it ends. For this every role in the token file needs `TEMPORARY` on the database (all roles have it unless you revoked it from `PUBLIC`), and the server must connect to the primary, not a read-only replica; it checks both when it starts.
- `set_config`, `U&` escapes and functions that answer for a role given by name are refused in queries on a shared server.
- Serve it behind TLS (a reverse proxy) when it listens beyond loopback: the token is a password.

## Use it from a service (REST API)

`governed-ontology api` offers the MCP tools over HTTP for services and agents that do not speak MCP. Like the MCP server, it logs in as one database user and never changes role, so every caller sees what that login sees: run one API per audience, each with its own login role.

```bash
export ONTOLOGY_DSN=postgresql://nina:secret@db:5432/app
export GOVERNED_ONTOLOGY_API_TOKEN=$(openssl rand -hex 24)   # required unless --host is loopback
governed-ontology api --graph shopgraph --host 0.0.0.0 --port 8080

curl -s -H "Authorization: Bearer $GOVERNED_ONTOLOGY_API_TOKEN" localhost:8080/v1/query \
  -d '{"cypher": "MATCH (c:Customers) RETURN c.name", "columns": ["name"], "as_of": "2026-01-15"}'
```

| Endpoint | What it does |
| --- | --- |
| `GET /healthz` | Whether the database answers; no token, no detail |
| `GET /openapi.json` | The OpenAPI 3.1 document |
| `GET /v1/whoami`, `GET /v1/labels` | The login and the labels it may read |
| `GET /v1/terms` | Business terms whose labels the login may all read |
| `GET /v1/definitions` | Approved rules and metrics on labels the login may read |
| `POST /v1/metric` | Compute an approved metric: `{"name", "since"?, "until"?, "as_of"?, "known_at"?}` |
| `POST /v1/query` | Read-only Cypher: `cypher`, `columns`, `as_of`, `known_at`, `max_rows` (up to 1000) |
| `POST /v1/sql`, `/v1/neighbors`, `/v1/paths` | The same for a graph in plain PostgreSQL ([without AGE](#without-age-plain-postgresql)) |
| `GET /v1/versions`, `GET /v1/spec?version=N`, `GET /v1/diff?from=A&to=B` | Ontology versions, a spec as YAML, and what changed; only versions the login proposed, approved or may approve |
| `POST /v1/propose` | A spec in YAML, for review. Only with `--allow-propose`; a person approves |

A permission error is 403, a refused or malformed request 400, a missing or wrong token 401. There is no "view as": a caller cannot ask for another role. Put TLS in front of it (an ingress or a reverse proxy); the server speaks plain HTTP. The server serves 32 requests at once and cuts a connection off after 30 seconds, so many slow clients can still fill it: when it is reachable beyond trusted callers, let the proxy limit connections per client.

## Deploy (container and Helm)

The image holds the CLI, the REST API and the MCP server; releases push it to `ghcr.io/workdd/governed-ontology`, and `docker build -t governed-ontology .` builds it from a checkout. It runs as a non-root user.

```bash
docker run --rm -e ONTOLOGY_DSN=postgresql://... ghcr.io/workdd/governed-ontology:0.20.2 status --graph shopgraph
```

`charts/governed-ontology` runs on Kubernetes, next to a PostgreSQL, and a Neo4j or Memgraph if the graph is there, that run elsewhere:

| Part | Values | Runs |
| --- | --- | --- |
| REST API | `api.enabled` (on), `api.port`, `api.allowPropose` | A Deployment and a Service; readiness on `/healthz` |
| App for a team | `app.enabled` (off), `app.publicUrl`, `app.allowedHosts`, `app.existingSecret` | A Deployment of one pod and a Service: [`start --tokens`](#serve-a-team). Point an Ingress with TLS at it |
| Load | `load.enabled`, `load.schedule`, `load.maxAge` | A CronJob running `load`, one at a time |
| Freshness | `status.enabled`, `status.schedule`, `status.maxAge` | A CronJob running `status --max-age`; its Job fails on a stale graph, so Job alerts see it |
| Cleanup | `prune.enabled`, `prune.schedule`, `prune.keepAll`, `prune.keepDaily`, `prune.keepMonthly` | A CronJob running `prune --yes` with that policy. Preview it by hand first |
| Audit | `audit.enabled`, `audit.schedule` | A CronJob running `audit`; its Job fails on a leak or on a grant the applied spec does not allow |
| Several graphs | `graphs` | The CronJobs above once per entry, each with its own schedules, store and Secret: [example](#with-helm) |
| Neo4j, Memgraph | `neo4j.uri`, `neo4j.database`, `memgraph.uri`, `memgraph.database` | The store's address for the API, the load and the audit |
| Time zone | `timeZone` | The `timeZone` of every CronJob. Set it on a cluster whose zone is not UTC, or the dashboard cannot tell the next run |

The chart does not create credentials: create a Secret and pass its name as `existingSecret`. To keep the API from holding the login that loads into Neo4j or Memgraph, give it a Secret of its own with `api.existingSecret`. Keys: `ONTOLOGY_DSN` (the API's reader login, never a superuser), `GOVERNED_ONTOLOGY_API_TOKEN`, and for the CronJobs `LOAD_DSN` (the graph owner), `ONTOLOGY_SOURCE_DSN`, and `AUDIT_DSN` (a login that belongs to every reader role, not a superuser). With `neo4j.uri`, also `GOVERNED_ONTOLOGY_NEO4J_USER` and `GOVERNED_ONTOLOGY_NEO4J_PASSWORD`; with `memgraph.uri`, the same with `MEMGRAPH`. With `app.enabled`, `APP_DSN` (the `NOINHERIT` login) and `APP_TOKENS` (the token file); a key taken out of the Secret stops working when Kubernetes updates the mounted file, about a minute later.

```bash
kubectl create secret generic shopgraph --from-literal=ONTOLOGY_DSN=postgresql://nina:...@db/app \
  --from-literal=GOVERNED_ONTOLOGY_API_TOKEN="$(openssl rand -hex 24)" \
  --from-literal=LOAD_DSN=postgresql://graph_owner:...@db/app --from-literal=ONTOLOGY_SOURCE_DSN=postgresql://...
helm install shopgraph charts/governed-ontology --set graph=shopgraph --set existingSecret=shopgraph \
  --set load.enabled=true --set status.enabled=true
```

Pods run as non-root with a read-only root filesystem and no capabilities. Proposing, approving and applying stay with people and the CLI; the chart never applies a spec.

