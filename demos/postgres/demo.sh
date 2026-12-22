#!/usr/bin/env bash
# The shop on plain PostgreSQL (store: postgres): no extension, the graph is ordinary tables under
# row-level security, and every reader asks in SQL.
#
#   docker run -d --name pg -e POSTGRES_PASSWORD=secret -p 5432:5432 postgres:16
#   export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
#   demos/postgres/demo.sh
#
# or, with nothing but Docker: docker compose -f demos/postgres/compose.yaml up
#
# Needs a superuser DSN on a database without the shop schema or shopgraph. Loads the shop three
# times (January, Cyd moves south in February, order 101 is cancelled in March), then asks the same
# questions as different roles, at different times, and checks every answer.
set -euo pipefail
: "${ONTOLOGY_DSN:?set ONTOLOGY_DSN to a superuser DSN on PostgreSQL}"
export ONTOLOGY_SOURCE_DSN="${ONTOLOGY_SOURCE_DSN:-$ONTOLOGY_DSN}"
here="$(cd "$(dirname "$0")" && pwd)"
shop="$here/../shop"
go=(governed-ontology)
py=(python3)
if ! command -v governed-ontology >/dev/null; then
  go=(uv run --project "$here/../.." governed-ontology)
  py=(uv run --project "$here/../.." python)
fi
sql() { psql -qAtX -v ON_ERROR_STOP=1 "$ONTOLOGY_DSN" "$@"; }
# the same DSN as the reviewer role, for a URI with or without parameters, or a key=value string
case "$ONTOLOGY_DSN" in
  postgres://*|postgresql://*) case "$ONTOLOGY_DSN" in *\?*) sep='&' ;; *) sep='?' ;; esac
                               as_reviewer="$ONTOLOGY_DSN${sep}options=-c%20role%3Dreviewer" ;;
  *) as_reviewer="$ONTOLOGY_DSN options='-c role=reviewer'" ;;
esac

# ask ROLE AS_OF KNOWN_AT SELECT: the rows ROLE gets, one per line, columns joined by |
# ('' for AS_OF or KNOWN_AT means now). A refused read prints "denied".
ask() {
  local out
  if out="$(sql --single-transaction -c "SET LOCAL ROLE $1" -c "SET LOCAL governed_ontology.as_of = '$2'" \
                -c "SET LOCAL governed_ontology.known_at = '$3'" -c "$4" 2>&1)"; then
    printf '%s\n' "$out"
  elif [[ "$out" == *"permission denied"* ]]; then
    echo denied
  else
    echo "$out" >&2
    return 1
  fi
}
# show TITLE ROLE AS_OF KNOWN_AT SELECT EXPECTED: print the answer and stop if it is not EXPECTED
show() {
  local got
  got="$(ask "$2" "$3" "$4" "$5" | paste -sd ' ' -)"
  printf '  %-34s %s\n' "$1" "${got:-(no rows)}"
  if [ "$got" != "$6" ]; then echo "    expected: ${6:-(no rows)}" >&2; exit 1; fi
}

if [ "$(sql -c "SELECT count(*) FROM pg_namespace WHERE nspname IN ('shop', 'shopgraph')")" != 0 ]; then
  echo "shop or shopgraph already exists: run the demo on a fresh database" >&2
  exit 1
fi
sql -f "$shop/source.sql"
sql -c "DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN CREATE ROLE reviewer IN ROLE ontology_owner; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_north') THEN CREATE ROLE sales_north IN ROLE sales, region_north; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_south') THEN CREATE ROLE sales_south IN ROLE sales, region_south; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sales_all') THEN CREATE ROLE sales_all IN ROLE sales, region_north, region_south; END IF;
END \$\$"

spec="$(mktemp -t shop-postgres.XXXXXX)"
trap 'rm -f "$spec"' EXIT
"${py[@]}" "$shop/for_store.py" postgres > "$spec"

echo "== propose the shop with store: postgres, approve as reviewer, apply"
"${go[@]}" ontology install
"${go[@]}" ontology propose "$spec"
"${go[@]}" ontology approve --graph shopgraph --version 1 --dsn "$as_reviewer"
"${go[@]}" apply --graph shopgraph --indexes

echo "== load 2026-01-01; Cyd moves north -> south, load 2026-02-01; order 101 cancelled, load 2026-03-01"
"${go[@]}" load --graph shopgraph --as-of 2026-01-01
sql -c "UPDATE shop.customers SET region = 'south' WHERE id = 3"
"${go[@]}" load --graph shopgraph --as-of 2026-02-01
before_mar="$(sql -c "SELECT to_json(clock_timestamp()) #>> '{}'")"
sleep 1
sql -c "DELETE FROM shop.payments WHERE order_id = 101" -c "DELETE FROM shop.orders WHERE id = 101"
"${go[@]}" load --graph shopgraph --as-of 2026-03-01

customers="SELECT properties->>'name' FROM shopgraph.\"Customers\" ORDER BY 1"
orders="SELECT c.properties->>'name' || ':' || (o.properties->>'id')
        FROM shopgraph.\"ORDERS_CUSTOMER\" e
        JOIN shopgraph.\"Orders\" o ON o.id = e.start_id JOIN shopgraph.\"Customers\" c ON c.id = e.end_id ORDER BY 1"
payments="SELECT properties->>'id' FROM shopgraph.\"Payments\" ORDER BY 1"

echo "== access: the same SELECT, four roles (row ACL on region)"
show "sales_north: customers" sales_north "" "" "$customers" "Ada"
show "sales_south: customers" sales_south "" "" "$customers" "Brook Cyd"
show "finance: customers (no region)" finance "" "" "$customers" ""
show "support: orders (no grant)" support "" "" "$orders" "denied"
show "sales_south: orders of its customers" sales_south "" "" "$orders" "Cyd:102"

echo "== valid time: as_of reads the past; a row needs the access of then and of now"
show "sales_north, as of January" sales_north 2026-01-15 "" "$customers" "Ada"
show "sales_south, as of January" sales_south 2026-01-15 "" "$customers" "Brook"
show "both regions, as of January" sales_all 2026-01-15 "" "$customers" "Ada Brook Cyd"
show "sales_north, as of February" sales_north 2026-02-15 "" "$customers" "Ada"
show "finance payments, as of February" finance 2026-02-15 "" "$payments" "1000 1001"
show "finance payments, as of March" finance 2026-03-15 "" "$payments" "1000"

echo "== transaction time: known_at reproduces what a report showed"
show "sales_south orders, before March load" sales_south "" "$before_mar" "$orders" "Brook:101 Cyd:102"
show "sales_south orders, now" sales_south "" "" "$orders" "Cyd:102"

echo "== audit: every reader's rows match the spec, no leak"
"${go[@]}" audit --graph shopgraph
echo "== done: the postgres store gave each role only its rows, now and in the past"
