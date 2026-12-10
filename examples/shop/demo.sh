#!/usr/bin/env bash
# The access and time scenarios of governed-ontology on the synthetic shop, in the dashboard.
#
#   docker run -d --name age -e POSTGRES_PASSWORD=secret -p 5432:5432 apache/age:release_PG16_1.6.0
#   export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
#   examples/shop/demo.sh          # then open http://127.0.0.1:8765/#scenarios
#
# Needs a superuser DSN on a database without the shop schema or shopgraph (a fresh container).
# Loads the shop on 2026-01-01, moves customer Cyd from north to south and adds an order,
# loads again on 2026-02-01, writes the scenarios to demo-scenarios.json and starts the dashboard.
set -euo pipefail
: "${ONTOLOGY_DSN:?set ONTOLOGY_DSN to a superuser DSN on PostgreSQL with AGE}"
export ONTOLOGY_SOURCE_DSN="${ONTOLOGY_SOURCE_DSN:-$ONTOLOGY_DSN}"
here="$(cd "$(dirname "$0")" && pwd)"
out="${DEMO_SCENARIOS:-$PWD/demo-scenarios.json}"
go=(governed-ontology)
command -v governed-ontology >/dev/null || go=(uv run --project "$here/../.." governed-ontology)
sql() { psql -qAtX -v ON_ERROR_STOP=1 "$ONTOLOGY_DSN" "$@"; }

sql -c 'CREATE EXTENSION IF NOT EXISTS age'
if [ "$(sql -c "SELECT count(*) FROM pg_namespace WHERE nspname IN ('shop', 'shopgraph')")" != 0 ]; then
  echo "shop or shopgraph already exists: run the demo on a fresh database" >&2
  exit 1
fi
sql -f "$here/source.sql"
sql -c "DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN CREATE ROLE reviewer IN ROLE ontology_owner; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_north') THEN CREATE ROLE sales_north IN ROLE sales, region_north; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_south') THEN CREATE ROLE sales_south IN ROLE sales, region_south; END IF;
END \$\$"

echo "== propose, approve as reviewer, apply"
"${go[@]}" ontology install
"${go[@]}" ontology propose "$here/ontology.yaml"
"${go[@]}" ontology approve --graph shopgraph --version 1 --dsn "$ONTOLOGY_DSN?options=-c%20role%3Dreviewer"
"${go[@]}" apply --graph shopgraph --indexes

echo "== load 2026-01-01"
"${go[@]}" load --graph shopgraph --as-of 2026-01-01
before_feb="$(sql -c "SELECT to_json(clock_timestamp()) #>> '{}'")"
sleep 1

echo "== Cyd moves north -> south, Ada orders again; load 2026-02-01"
sql -c "UPDATE shop.customers SET region = 'south' WHERE id = 3" \
    -c "INSERT INTO shop.orders VALUES (103, 1, 10, 2)"
"${go[@]}" load --graph shopgraph --as-of 2026-02-01

orders='MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name, c.region, o.id ORDER BY o.id'
customers='MATCH (c:Customers) RETURN c.name, c.region ORDER BY c.name'
cat > "$out" <<JSON
[
  {"title": "Access: who sees which orders",
   "description": "Now, four roles. support has no grant on Orders and is denied. finance is granted Orders and Customers but no region role, so the row ACL hides every customer and each edge with a hidden endpoint. sales_north and sales_south see the customers of their own region; Orders has no row ACL, so both see every order but only the edges to customers they may see.",
   "cypher": "$orders", "columns": ["customer", "region", "order_id"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "sales_north", "role": "sales_north"}, {"label": "sales_south", "role": "sales_south"},
            {"label": "finance", "role": "finance"}, {"label": "support", "role": "support"}]},
  {"title": "Valid time: as_of",
   "description": "Cyd moved from north to south on 2026-02-01. As of January Cyd is in sales_north's view; as of February in sales_south's. One setting, governed_ontology.as_of, reads the past.",
   "cypher": "$customers", "columns": ["customer", "region"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "sales_north, January", "role": "sales_north", "as_of": "2026-01-15"},
            {"label": "sales_north, February", "role": "sales_north", "as_of": "2026-02-15"},
            {"label": "sales_south, January", "role": "sales_south", "as_of": "2026-01-15"},
            {"label": "sales_south, February", "role": "sales_south", "as_of": "2026-02-15"}]},
  {"title": "Transaction time: known_at",
   "description": "The same question, sales_north's orders as of 2026-02-15, asked twice: as the graph stood before the February load ran, and now. A report produced before that load showed Cyd and no order 103; known_at reproduces it.",
   "cypher": "$orders", "columns": ["customer", "region", "order_id"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "before the February load", "role": "sales_north", "as_of": "2026-02-15", "known_at": "$before_feb"},
            {"label": "now", "role": "sales_north", "as_of": "2026-02-15"}]}
]
JSON
echo "== scenarios written to $out"
[ "${DEMO_SERVE:-1}" = 0 ] && exit 0   # CI checks the scenarios without starting the dashboard
exec "${go[@]}" dashboard --graph shopgraph --scenarios "$out"
