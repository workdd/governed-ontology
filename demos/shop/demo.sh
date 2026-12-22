#!/usr/bin/env bash
# The access and time scenarios of governed-ontology on the synthetic shop, in the dashboard.
#
#   docker run -d --name age -e POSTGRES_PASSWORD=secret -p 5432:5432 apache/age:release_PG16_1.6.0
#   export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
#   demos/shop/demo.sh          # then open http://127.0.0.1:8765/#scenarios
#
# Needs a superuser DSN on a database without the shop schema or shopgraph (a fresh container).
# Shows the business terms each role is given, loads the shop four times, one change each month, writes the scenarios to demo-scenarios.json
# and starts the dashboard:
#   2026-01-01  first load
#   2026-02-01  customer Cyd moves from north to south; Ada places order 103
#   2026-03-01  order 101 (Brook's) is cancelled: it and its payment are deleted from the source
#   2026-04-01  customer Ada is renamed "Ada L."
set -euo pipefail
: "${ONTOLOGY_DSN:?set ONTOLOGY_DSN to a superuser DSN on PostgreSQL with AGE}"
export ONTOLOGY_SOURCE_DSN="${ONTOLOGY_SOURCE_DSN:-$ONTOLOGY_DSN}"
here="$(cd "$(dirname "$0")" && pwd)"
out="${DEMO_SCENARIOS:-$PWD/demo-scenarios.json}"
go=(governed-ontology)
command -v governed-ontology >/dev/null || go=(uv run --project "$here/../.." governed-ontology)
sql() { psql -qAtX -v ON_ERROR_STOP=1 "$ONTOLOGY_DSN" "$@"; }
# the same DSN as the reviewer role, for a URI with or without parameters, or a key=value string
case "$ONTOLOGY_DSN" in
  postgres://*|postgresql://*) case "$ONTOLOGY_DSN" in *\?*) sep='&' ;; *) sep='?' ;; esac
                               as_reviewer="$ONTOLOGY_DSN${sep}options=-c%20role%3Dreviewer" ;;
  *) as_reviewer="$ONTOLOGY_DSN options='-c role=reviewer'" ;;
esac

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
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_all') THEN CREATE ROLE sales_all IN ROLE sales, region_north, region_south; END IF;
END \$\$"

echo "== propose, approve as reviewer, apply"
"${go[@]}" ontology install
"${go[@]}" ontology propose "$here/ontology.yaml"
"${go[@]}" ontology approve --graph shopgraph --version 1 --dsn "$as_reviewer"
"${go[@]}" apply --graph shopgraph --indexes

echo "== business terms each role is given (a term needs every label it reads)"
for r in sales finance support; do
  echo "  $r: $(sql -c "SELECT coalesce(string_agg(k, ', ' ORDER BY k), '(none)') FROM jsonb_object_keys(governed_ontology.terms_for('shopgraph', '$r')) k")"
done

echo "== load 2026-01-01"
"${go[@]}" load --graph shopgraph --as-of 2026-01-01
before_feb="$(sql -c "SELECT to_json(clock_timestamp()) #>> '{}'")"
sleep 1

echo "== Cyd moves north -> south, Ada orders again; load 2026-02-01"
sql -c "UPDATE shop.customers SET region = 'south' WHERE id = 3" \
    -c "INSERT INTO shop.orders VALUES (103, 1, 10, 2)"
"${go[@]}" load --graph shopgraph --as-of 2026-02-01
sleep 1

echo "== order 101 cancelled: deleted with its payment; load 2026-03-01"
sql -c "DELETE FROM shop.payments WHERE order_id = 101" -c "DELETE FROM shop.orders WHERE id = 101"
"${go[@]}" load --graph shopgraph --as-of 2026-03-01
before_apr="$(sql -c "SELECT to_json(clock_timestamp()) #>> '{}'")"
sleep 1

echo "== Ada renamed; load 2026-04-01"
sql -c "UPDATE shop.customers SET name = 'Ada L.' WHERE id = 1"
"${go[@]}" load --graph shopgraph --as-of 2026-04-01

echo "== a tag names the end of January and keeps it from cleanup; the timeline lists every instant to go back to"
"${go[@]}" tag january-close --graph shopgraph --as-of 2026-01-31 --note "the January report was made from this"
"${go[@]}" timeline --graph shopgraph
echo "== what changed since then"
"${go[@]}" changes --graph shopgraph --from january-close --to 2026-04-01
echo "== what a retention policy would delete (nothing is deleted without --yes)"
"${go[@]}" prune --graph shopgraph --keep-all 7d --keep-daily 90d --keep-monthly forever

orders='MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name, c.region, o.id ORDER BY o.id'
customers='MATCH (c:Customers) RETURN c.name, c.region ORDER BY c.name'
payments='MATCH (p:Payments)-[:PAYMENTS_ORDER]->(o:Orders) RETURN o.id, p.id ORDER BY o.id'
cat > "$out" <<JSON
[
  {"title": "Access: who sees which orders",
   "description": "Now, four roles. support has no grant on Orders and is denied. finance is granted Orders and Customers but no region role, so the row ACL hides every customer and each edge with a hidden endpoint. sales_north and sales_south see the customers of their own region; Orders has no row ACL, so both see every order but only the edges to customers they may see.",
   "cypher": "$orders", "columns": ["customer", "region", "order_id"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "sales_north", "role": "sales_north"}, {"label": "sales_south", "role": "sales_south"},
            {"label": "finance", "role": "finance"}, {"label": "support", "role": "support"}]},
  {"title": "Valid time: a customer changes region",
   "description": "Cyd moved from north to south on 2026-02-01. A past row needs the access of then and of now: in January Cyd was in the north, now in the south, so of January's Cyd neither region's team sees anything. sales_all, in both regions, does. From February on Cyd is in sales_south's view. One setting, governed_ontology.as_of, reads the past.",
   "cypher": "$customers", "columns": ["customer", "region"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "sales_north, January", "role": "sales_north", "as_of": "2026-01-15"},
            {"label": "sales_south, January", "role": "sales_south", "as_of": "2026-01-15"},
            {"label": "sales_all, January", "role": "sales_all", "as_of": "2026-01-15"},
            {"label": "sales_south, February", "role": "sales_south", "as_of": "2026-02-15"}]},
  {"title": "Valid time: one role, four months",
   "description": "sales_south's orders in the middle of each month. January: Brook's order 101. February: Cyd joins the south with order 102. March: order 101 was cancelled and deleted. April: no change for the south.",
   "cypher": "$orders", "columns": ["customer", "region", "order_id"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "January", "role": "sales_south", "as_of": "2026-01-15"},
            {"label": "February", "role": "sales_south", "as_of": "2026-02-15"},
            {"label": "March", "role": "sales_south", "as_of": "2026-03-15"},
            {"label": "April", "role": "sales_south", "as_of": "2026-04-15"}]},
  {"title": "Valid time: a deleted row stays in the past",
   "description": "Order 101 and its payment were deleted from the source before the March load. The load closes their versions instead of erasing them: as of February finance still sees both, as of March they are gone.",
   "cypher": "$payments", "columns": ["order_id", "payment_id"], "labels": ["Payments", "Orders"],
   "runs": [{"label": "finance, February", "role": "finance", "as_of": "2026-02-15"},
            {"label": "finance, March", "role": "finance", "as_of": "2026-03-15"}]},
  {"title": "Valid time: a property changes",
   "description": "Ada was renamed on 2026-04-01. The load writes a new version of the same customer; as of March the old name answers, as of April the new one.",
   "cypher": "$orders", "columns": ["customer", "region", "order_id"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "sales_north, March", "role": "sales_north", "as_of": "2026-03-15"},
            {"label": "sales_north, April", "role": "sales_north", "as_of": "2026-04-15"}]},
  {"title": "Transaction time: what a report showed",
   "description": "The same question, sales_north's orders now, as the graph stood before the February load, before the April load, and now. Before February the graph held one order of Ada's, before April two under her old name, and now two under the new one: known_at reads each state back. Cyd's order 102 was in the north before February too; Cyd is in the south now, so sales_north no longer sees it, not even in the past.",
   "cypher": "$orders", "columns": ["customer", "region", "order_id"], "labels": ["Orders", "Customers"],
   "runs": [{"label": "before the February load", "role": "sales_north", "known_at": "$before_feb"},
            {"label": "before the April load", "role": "sales_north", "known_at": "$before_apr"},
            {"label": "now", "role": "sales_north"}]}
]
JSON
echo "== scenarios written to $out"
[ "${DEMO_SERVE:-1}" = 0 ] && exit 0   # CI checks the scenarios without starting the dashboard
exec "${go[@]}" dashboard --graph shopgraph --scenarios "$out"
