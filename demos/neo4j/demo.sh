#!/usr/bin/env bash
# The shop on Neo4j Enterprise (store: neo4j): the graph lives in Neo4j, its access is Neo4j's own
# privileges written from the spec; the spec, approval, load log and roles stay in PostgreSQL.
#
# With nothing but Docker, after reading Neo4j's licence (https://neo4j.com/terms/licensing/):
#
#   NEO4J_ACCEPT_LICENSE_AGREEMENT=eval docker compose -f demos/neo4j/compose.yaml up --abort-on-container-exit
#
# or against servers of your own:
#
#   export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres     # superuser, fresh database
#   export GOVERNED_ONTOLOGY_NEO4J_URI=bolt://localhost:7687 GOVERNED_ONTOLOGY_NEO4J_USER=neo4j \
#          GOVERNED_ONTOLOGY_NEO4J_PASSWORD=...                                  # an empty Neo4j database
#   demos/neo4j/demo.sh
#
# Neo4j Community Edition has no roles or privileges: `apply` refuses it and the demo stops there.
# Loads the shop twice (January, then Cyd moves south in February), asks the same questions as
# different roles and checks every answer.
set -euo pipefail
: "${ONTOLOGY_DSN:?set ONTOLOGY_DSN to a superuser DSN on PostgreSQL}"
: "${GOVERNED_ONTOLOGY_NEO4J_URI:?set GOVERNED_ONTOLOGY_NEO4J_URI (and _USER, _PASSWORD) to an empty Neo4j Enterprise database}"
export ONTOLOGY_SOURCE_DSN="${ONTOLOGY_SOURCE_DSN:-$ONTOLOGY_DSN}"
here="$(cd "$(dirname "$0")" && pwd)"
shop="$here/../shop"
go=(governed-ontology)
py=(python3)
if ! command -v governed-ontology >/dev/null; then
  go=(uv run --project "$here/../.." --extra neo4j governed-ontology)
  py=(uv run --project "$here/../.." --extra neo4j python)
fi
sql() { psql -qAtX -v ON_ERROR_STOP=1 "$ONTOLOGY_DSN" "$@"; }
# the same DSN as the reviewer role, for a URI with or without parameters, or a key=value string
case "$ONTOLOGY_DSN" in
  postgres://*|postgresql://*) case "$ONTOLOGY_DSN" in *\?*) sep='&' ;; *) sep='?' ;; esac
                               as_reviewer="$ONTOLOGY_DSN${sep}options=-c%20role%3Dreviewer" ;;
  *) as_reviewer="$ONTOLOGY_DSN options='-c role=reviewer'" ;;
esac
# show TITLE ROLE CYPHER EXPECTED [ask.py options]: print the answer and stop if it is not EXPECTED
show() {
  local title=$1 role=$2 cypher=$3 want=$4 got
  shift 4
  got="$("${py[@]}" "$here/ask.py" "$role" "$cypher" "$@" | paste -sd ' ' -)"
  printf '  %-36s %s\n' "$title" "${got:-(no rows)}"
  case "$want" in
    refused*) [[ "$got" == refused* ]] && return ;;
    *) [ "$got" = "$want" ] && return ;;
  esac
  echo "    expected: ${want:-(no rows)}" >&2
  exit 1
}

if [ "$(sql -c "SELECT count(*) FROM pg_namespace WHERE nspname = 'shop'")" != 0 ]; then
  echo "the shop schema already exists: run the demo on a fresh database" >&2
  exit 1
fi
sql -f "$shop/source.sql"
sql -c "DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN CREATE ROLE reviewer IN ROLE ontology_owner; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_north') THEN CREATE ROLE sales_north IN ROLE sales, region_north; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_south') THEN CREATE ROLE sales_south IN ROLE sales, region_south; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_all') THEN CREATE ROLE sales_all IN ROLE sales, region_north, region_south; END IF;
END \$\$"

spec="$(mktemp -t shop-neo4j.XXXXXX)"
trap 'rm -f "$spec"' EXIT
"${py[@]}" "$shop/for_store.py" neo4j > "$spec"

echo "== propose the shop with store: neo4j, approve as reviewer, apply (writes Neo4j roles and privileges)"
"${go[@]}" ontology install
"${go[@]}" ontology propose "$spec"
"${go[@]}" ontology approve --graph shopgraph --version 1 --dsn "$as_reviewer"
"${go[@]}" apply --graph shopgraph --indexes

echo "== load 2026-01-01; Cyd moves north -> south, load 2026-02-01"
"${go[@]}" load --graph shopgraph --as-of 2026-01-01
sql -c "UPDATE shop.customers SET region = 'south' WHERE id = 3"
"${go[@]}" load --graph shopgraph --as-of 2026-02-01

customers='MATCH (c:Customers) RETURN c.name ORDER BY c.name'
orders="MATCH (o:Orders)-[:ORDERS_CUSTOMER]->(c:Customers) RETURN c.name + ':' + toString(o.id) AS x ORDER BY x"
payments='MATCH (p:Payments) RETURN p.id ORDER BY p.id'

echo "== access: the same Cypher, four roles (Neo4j privileges, row ACL on region)"
show "sales_north: customers" sales_north "$customers" "Ada"
show "sales_south: customers" sales_south "$customers" "Brook Cyd"
show "finance: customers (no region)" finance "$customers" ""
show "sales_north: orders with customer" sales_north "$orders" "Ada:100"
show "sales_south: orders with customer" sales_south "$orders" "Brook:101 Cyd:102"
show "support: payments (not a reader)" support "$payments" ""
show "finance: payments" finance "$payments" "1000 1001"
# Ada, the 3 orders, 2 products and 4 reviews: not Brook, Cyd or the payments
show "sales_north: MATCH (n), any label" sales_north 'MATCH (n) RETURN count(n)' "10"

echo "== history: the old version of Cyd is kept out of the current graph"
show "the login itself: closed customers" - 'MATCH (c:Customers__closed) RETURN c.name' "Cyd"
show "sales_north: closed customers" sales_north 'MATCH (c:Customers__closed) RETURN c.name' ""
echo "== as_of reads a time slice (a database built on first use); a row needs the access of then and of now"
show "sales_north: as of January" sales_north "$customers" "Ada" --as-of 2026-01-15
show "both regions: as of January" sales_all "$customers" "Ada Brook Cyd" --as-of 2026-01-15
show "sales_south: as of January" sales_south "$customers" "Brook" --as-of 2026-01-15
show "sales_north: January, any label" sales_north 'MATCH (n:Customers) RETURN count(n)' "1" --as-of 2026-01-20

echo "== readers cannot write"
show "sales_north: CREATE" sales_north "CREATE (x:Customers {name: 'Eve'}) RETURN x.name" "refused"

echo "== audit: probes every reader by impersonation, compares Neo4j's privileges with the spec"
"${go[@]}" audit --graph shopgraph
"${go[@]}" audit --graph shopgraph --as-of 2026-01-15
echo "== done: Neo4j gave each role only its rows, now and as of January; writes stayed out of reach"
