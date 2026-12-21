#!/usr/bin/env bash
# The shop on Memgraph (store: memgraph): the graph lives in Memgraph; the spec, approval, load log
# and roles stay in PostgreSQL. With nothing but Docker:
#
#   docker compose -f demos/memgraph/compose.yaml up --abort-on-container-exit --exit-code-from demo
#
# or against servers of your own:
#
#   export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres     # superuser, fresh database
#   export GOVERNED_ONTOLOGY_MEMGRAPH_URI=bolt://localhost:7687 GOVERNED_ONTOLOGY_MEMGRAPH_USER=admin \
#          GOVERNED_ONTOLOGY_MEMGRAPH_PASSWORD=...                               # an empty Memgraph database
#   demos/memgraph/demo.sh
#
# It runs on Memgraph Community, which has no privileges: `apply` refuses it, and the demo shows what
# the store does without them (history kept out of the current graph, writes and procedure calls
# refused) and the privileges apply would write on Enterprise. Memgraph Enterprise needs a licence
# key; the demo does not apply on it, since those privileges are not measured by this project.
set -euo pipefail
: "${ONTOLOGY_DSN:?set ONTOLOGY_DSN to a superuser DSN on PostgreSQL}"
: "${GOVERNED_ONTOLOGY_MEMGRAPH_URI:?set GOVERNED_ONTOLOGY_MEMGRAPH_URI (and _USER, _PASSWORD) to an empty Memgraph database}"
export ONTOLOGY_SOURCE_DSN="${ONTOLOGY_SOURCE_DSN:-$ONTOLOGY_DSN}"
here="$(cd "$(dirname "$0")" && pwd)"
shop="$here/../shop"
go=(governed-ontology)
py=(python3)
if ! command -v governed-ontology >/dev/null; then
  go=(uv run --project "$here/../.." --extra memgraph governed-ontology)
  py=(uv run --project "$here/../.." --extra memgraph python)
fi
sql() { psql -qAtX -v ON_ERROR_STOP=1 "$ONTOLOGY_DSN" "$@"; }
case "$ONTOLOGY_DSN" in
  postgres://*|postgresql://*) case "$ONTOLOGY_DSN" in *\?*) sep='&' ;; *) sep='?' ;; esac
                               as_reviewer="$ONTOLOGY_DSN${sep}options=-c%20role%3Dreviewer" ;;
  *) as_reviewer="$ONTOLOGY_DSN options='-c role=reviewer'" ;;
esac
# show TITLE ROLE CYPHER EXPECTED [ask.py options]: print the answer and stop if it is not EXPECTED
show() {
  local title=$1 role=$2 cypher=$3 want=$4 got
  shift 4
  got="$("${py[@]}" "$here/../neo4j/ask.py" "$role" "$cypher" "$@" | paste -sd ' ' -)"
  printf '  %-40s %s\n' "$title" "${got:-(no rows)}"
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
END \$\$"

spec="$(mktemp -t shop-memgraph.XXXXXX)"
trap 'rm -f "$spec"' EXIT
"${py[@]}" "$shop/for_store.py" memgraph > "$spec"

echo "== propose the shop with store: memgraph (no row ACL: Memgraph cannot grant on a property's value), approve"
"${go[@]}" ontology install
"${go[@]}" ontology propose "$spec"
"${go[@]}" ontology approve --graph shopgraph --version 1 --dsn "$as_reviewer"

echo "== what apply writes on Memgraph Enterprise: one user per reader, MATCH only, READ on its labels"
"${go[@]}" policy render "$spec" | grep -E '^(//|CREATE USER go_shopgraph__finance|GRANT .* go_shopgraph__finance)'

echo "== apply on Community: refused, as it has no privileges to keep readers apart"
if out="$("${go[@]}" apply --graph shopgraph 2>&1)"; then
  echo "apply passed: this Memgraph has an Enterprise licence. The demo is written for Community; stop." >&2
  exit 1
fi
printf '  %s\n' "$out" | tail -1
grep -q "Memgraph Community has no privileges" <<<"$out"

echo "== load 2026-01-01; Cyd moves north -> south, load 2026-02-01 (with the reviewed spec file: nothing was applied)"
"${go[@]}" load --graph shopgraph --spec "$spec" --as-of 2026-01-01
sql -c "UPDATE shop.customers SET region = 'south' WHERE id = 3"
"${go[@]}" load --graph shopgraph --spec "$spec" --as-of 2026-02-01

customers='MATCH (c:Customers) RETURN c.name + ":" + c.region AS x ORDER BY x'
echo "== the login's view: the current graph, with history moved aside"
show "current customers" - "$customers" "Ada:north Brook:south Cyd:south"
show "closed versions (no reader is granted them)" - 'MATCH (c:Customers__closed) RETURN c.name + ":" + c.region' "Cyd:north"
show "a path search (BFS)" - 'MATCH p = (o:Orders {id: 102})-[*BFS ..2]-(c:Customers) RETURN c.name' "Cyd"
show "as of January" - "$customers" "refused" --as-of 2026-01-15

echo "== reads stay reads: an explicit transaction that is rolled back, and no procedure calls"
show "CREATE" - "CREATE (x:Customers {name: 'Eve'}) RETURN x.name" "refused"
show "SET" - "MATCH (c:Customers) SET c.name = 'Eve' RETURN c.name" "refused"
show "CALL a procedure" - "CALL mg.procedures() YIELD name RETURN name" "refused"
show "still three customers" - 'MATCH (c:Customers) RETURN count(c)' "3"
show "a reader on Community: no impersonation" finance 'MATCH (n) RETURN count(n)' "refused"
echo "== done: the graph and its history live in Memgraph; reader isolation needs Memgraph Enterprise"
