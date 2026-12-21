# Demos

Each demo starts from an empty database, loads a small synthetic dataset, and shows what each role
can read. All data is made up. Every demo checks its own answers, so a run that finishes is a run
where every role saw exactly what the spec allows.

| Demo | What it shows | Graph store | Run it (Docker only) | In CI |
| --- | --- | --- | --- | --- |
| [shop](shop) | One Cypher query side by side for four roles, at different valid times (`as_of`) and as it was known before a load (`known_at`), in the dashboard. The [live demo](https://workdd.github.io/governed-ontology/) is built from it | Apache AGE | `docker compose -f demos/shop/compose.yaml up`, then open http://127.0.0.1:8765/#scenarios | yes, and Pages |
| [notes](notes) | Retrieval chunks take the access of the document they came from (`row_acl: {from: EDGE}`): once a document is shared, its chunks follow from that time on | Apache AGE | `demos/notes/demo.sh` on PostgreSQL with AGE | yes |
| [postgres](postgres) | The same shop on plain PostgreSQL, no extension: the graph is ordinary tables under row-level security, and readers ask in SQL, now and in the past | PostgreSQL | `docker compose -f demos/postgres/compose.yaml up --abort-on-container-exit` | yes |
| [neo4j](neo4j) | The same shop in Neo4j Enterprise: `apply` writes Neo4j roles and privileges, each role gets only its rows, history and writes stay out of reach, and `audit` finds no leak | Neo4j 5.26 Enterprise | `NEO4J_ACCEPT_LICENSE_AGREEMENT=eval docker compose -f demos/neo4j/compose.yaml up --abort-on-container-exit` | no (licence) |

## The shop

All four shop-based demos use [shop/source.sql](shop/source.sql) and [shop/ontology.yaml](shop/ontology.yaml):
three customers in two regions, three orders, two payments, products and reviews, and the roles
`sales`, `finance`, `support`, `region_north` and `region_south`. `sales_north` and `sales_south`
are sales people of one region each. A customer is visible only to the region it is in, Payments
only to finance, Orders to sales and finance.

The postgres and neo4j demos use the same spec with `store:` set and `policy.vle_roles` (AGE only)
removed: [shop/for_store.py](shop/for_store.py) prints it.

## Running a demo on your own servers

Every `demo.sh` takes a superuser `ONTOLOGY_DSN` on a fresh database and stops if the shop is
already there. Without an installed `governed-ontology` it runs the checkout with `uv`.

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
