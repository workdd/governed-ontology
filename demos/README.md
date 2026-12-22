# Demos

Each demo starts from an empty database, loads a small synthetic dataset, and shows what each role
can read. All data is made up. The postgres, neo4j and memgraph demos check every answer themselves, so a run
that finishes is one where every role saw exactly what the spec allows. The shop and notes demos write
their scenarios for the dashboard; their answers are checked by `check_demo.py`, which CI runs
(`uv run python demos/shop/check_demo.py "$ONTOLOGY_DSN" demo-scenarios.json`).

| Demo | What it shows | Graph store | Run it | In CI |
| --- | --- | --- | --- | --- |
| [shop](shop) | One Cypher query side by side for four roles, at different valid times (`as_of`) and as it was known before a load (`known_at`), in the dashboard. [See it live](https://workdd.github.io/governed-ontology/demo/shop/#compare) | Apache AGE | `docker compose -f demos/shop/compose.yaml up`, then open http://127.0.0.1:8765 | yes, and Pages |
| [market](market) | `docker compose up` in the root of the repository opens the app on it. A made-up market over twelve monthly loads: customers, orders, products, suppliers and reviews, a customer who changes region, a deleted order, and a second version of the ontology. The [live demo](https://workdd.github.io/governed-ontology/demo/) is built from it | Apache AGE | `python demos/market/demo.py DSN market-scenarios.json` on a fresh database, then `governed-ontology dashboard --dsn DSN --graph marketgraph --scenarios market-scenarios.json` | tests, and Pages |
| [notes](notes) | Retrieval chunks take the access of the document they came from (`row_acl: {from: EDGE}`): once a document is shared, its chunks follow from that time on | Apache AGE | `demos/notes/demo.sh`: needs PostgreSQL with AGE, `psql`, and `governed-ontology` or `uv` on your machine (see below) | yes |
| [postgres](postgres) | The same shop on plain PostgreSQL, no extension: the graph is ordinary tables under row-level security, and readers ask in SQL, now and in the past | PostgreSQL | `docker compose -f demos/postgres/compose.yaml up --abort-on-container-exit` | yes |
| [neo4j](neo4j) | The same shop in Neo4j Enterprise: `apply` writes Neo4j roles and privileges, each role gets only its rows, now and `as_of` January (a time slice), writes stay out of reach, and `audit` finds no leak | Neo4j 5.26 Enterprise | `NEO4J_ACCEPT_LICENSE_AGREEMENT=eval docker compose -f demos/neo4j/compose.yaml up --abort-on-container-exit` | no (licence) |
| [memgraph](memgraph) | The same shop in Memgraph Community: history moved aside, writes and procedure calls refused, `apply` refused for lack of privileges, and the privileges it would write on Enterprise | Memgraph 3.15 Community | `docker compose -f demos/memgraph/compose.yaml up --abort-on-container-exit --exit-code-from demo` | yes |

## The shop

The shop, postgres, neo4j and memgraph demos use [shop/source.sql](shop/source.sql) and [shop/ontology.yaml](shop/ontology.yaml):
three customers in two regions, three orders, two payments, products and reviews, and the roles
`sales`, `finance`, `support`, `region_north` and `region_south`. `sales_north` and `sales_south`
are sales people of one region each. A customer is visible only to the region it is in, Payments
only to finance, Orders to sales and finance.

The postgres, neo4j and memgraph demos use the same spec with `store:` set and `policy.vle_roles` (AGE only)
removed (memgraph also drops the row ACL, which Memgraph's privileges cannot express): [shop/for_store.py](shop/for_store.py) prints it.

## Running a demo on your own servers

Every `demo.sh` takes a superuser `ONTOLOGY_DSN` on a fresh database and stops if the shop is
already there. They call `psql`, and without an installed `governed-ontology` they run the checkout with `uv`.

```bash
export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
demos/postgres/demo.sh
```

The neo4j demo also needs `GOVERNED_ONTOLOGY_NEO4J_URI`, `_USER` and `_PASSWORD` for an empty Neo4j
Enterprise database; on Community Edition `apply` refuses, as it has no roles to keep readers apart.
Neo4j Enterprise needs you to accept its licence ([terms](https://neo4j.com/terms/licensing/)): the
compose file only passes on the value you set.

## Removing a demo

`docker compose -f demos/<name>/compose.yaml down -v` removes its containers and data.
