#!/usr/bin/env bash
# Retrieval chunks that take their document's access: the notes example of governed-ontology.
#
#   docker run -d --name age -e POSTGRES_PASSWORD=secret -p 5432:5432 apache/age:release_PG16_1.6.0
#   export ONTOLOGY_DSN=postgresql://postgres:secret@localhost:5432/postgres
#   demos/notes/demo.sh          # then open http://127.0.0.1:8765/#scenarios
#
# Needs a superuser DSN on a database without the notes schema or notegraph (a fresh container).
# Loads the notes three times:
#   2026-01-01  first load
#   2026-02-01  Atlas shares its tide note with every member (its team is cleared)
#   2026-03-01  a passage of Atlas's budget note is edited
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
if [ "$(sql -c "SELECT count(*) FROM pg_namespace WHERE nspname IN ('notes', 'notegraph')")" != 0 ]; then
  echo "notes or notegraph already exists: run the demo on a fresh database" >&2
  exit 1
fi
sql -f "$here/source.sql"
sql -c "DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reviewer') THEN CREATE ROLE reviewer IN ROLE ontology_owner; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ana') THEN CREATE ROLE ana IN ROLE member, team_atlas; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ben') THEN CREATE ROLE ben IN ROLE member, team_beacon; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cy') THEN CREATE ROLE cy IN ROLE member; END IF;
END \$\$"

echo "== propose, approve as reviewer, apply"
"${go[@]}" ontology install
"${go[@]}" ontology propose "$here/ontology.yaml"
"${go[@]}" ontology approve --graph notegraph --version 1 --dsn "$as_reviewer"
"${go[@]}" apply --graph notegraph --indexes

echo "== load 2026-01-01"
"${go[@]}" load --graph notegraph --as-of 2026-01-01
sleep 1

echo "== Atlas shares the tide note; load 2026-02-01"
sql -c "UPDATE notes.note SET team = NULL, updated_at = '2026-02-01Z' WHERE id = 1"
"${go[@]}" load --graph notegraph --as-of 2026-02-01
sleep 1

echo "== a budget passage is edited; load 2026-03-01"
sql -c "UPDATE notes.passage SET body = 'We keep 20 percent of the budget for the tide gauge.' WHERE id = 21"
"${go[@]}" load --graph notegraph --as-of 2026-03-01

echo "== audit: every role sees exactly what the spec allows"
"${go[@]}" audit --graph notegraph --role ana --role ben --role cy

retrieve="MATCH (p:Passage)-[:PASSAGE_NOTE]->(n:Note) WHERE p.body CONTAINS 'tide' RETURN n.title, p.body ORDER BY p.id"
chunks='MATCH (p:Passage) RETURN p.id, p.body ORDER BY p.id'
cat > "$out" <<JSON
[
  {"title": "Access: what a retrieval for 'tide' returns",
   "description": "The same retrieval query as three members. ana is in Atlas and gets Atlas's passages and the shared reading list; ben is in Beacon and gets only the shared ones; cy is in no team and gets the same. Passages have no access column: each takes its note's through PASSAGE_NOTE (row_acl.from).",
   "cypher": "$retrieve", "columns": ["note", "passage"], "labels": ["Passage", "Note"],
   "runs": [{"label": "ana (Atlas)", "role": "ana"}, {"label": "ben (Beacon)", "role": "ben"}, {"label": "cy (no team)", "role": "cy"}]},
  {"title": "Inherited access follows the note over time",
   "description": "Atlas shared its tide note on 2026-02-01. The note's passages were Atlas's only in January and every member's from February: ben retrieves them as of February, not as of January.",
   "cypher": "$retrieve", "columns": ["note", "passage"], "labels": ["Passage", "Note"],
   "runs": [{"label": "ben, January", "role": "ben", "as_of": "2026-01-15"}, {"label": "ben, February", "role": "ben", "as_of": "2026-02-15"}]},
  {"title": "Valid time: an edited passage",
   "description": "A passage of Atlas's budget note was edited on 2026-03-01. As of February ana retrieves the old text, as of March the new one; ben never sees either.",
   "cypher": "$chunks", "columns": ["id", "body"], "labels": ["Passage"],
   "runs": [{"label": "ana, February", "role": "ana", "as_of": "2026-02-15"}, {"label": "ana, March", "role": "ana", "as_of": "2026-03-15"},
            {"label": "ben, March", "role": "ben", "as_of": "2026-03-15"}]}
]
JSON
echo "== scenarios written to $out"
[ "${DEMO_SERVE:-1}" = 0 ] && exit 0
exec "${go[@]}" dashboard --graph notegraph --scenarios "$out"
