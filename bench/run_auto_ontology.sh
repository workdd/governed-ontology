#!/bin/zsh
# Run NVIDIA Auto Ontology (ingest + compile) on each loaded BIRD database and export its relations.
#   AO_DIR=... PG=postgresql://postgres:local@127.0.0.1:5544 bench/run_auto_ontology.sh RESULTS_DIR db ...
# Needs: an Auto Ontology checkout in AO_DIR (see bench/README.md for the commit and .env),
# bench/auto_ontology/bge_m3_server.py on 8898 and bench/auto_ontology/model_proxy.py on 8899.
set -e
OUT=${1:A}; shift
HERE=${0:A:h}
: ${AO_DIR:?set AO_DIR to the Auto Ontology checkout}
PG=${PG:-postgresql://postgres:local@127.0.0.1:5544}
LOG=${AO_CALL_LOG:-ao_calls.jsonl}
mkdir -p $OUT/auto_ontology
chats(){ local n; n=$(grep -c '"kind": "chat"' $LOG 2>/dev/null) || true; print ${n:-0}; }
for db in "$@"; do
  store=ao_$db
  # one store database per source database; .env points Auto Ontology at both
  psql $PG/postgres -qc "DROP DATABASE IF EXISTS $store WITH (FORCE)" -c "CREATE DATABASE $store"
  psql $PG/$store -qc "CREATE EXTENSION IF NOT EXISTS vector"
  sed -i.bak -e "s|^POSTGRES_DATABASE=.*|POSTGRES_DATABASE=$store|" \
             -e "s|^CONNECTION_STRINGS=.*|CONNECTION_STRINGS=$PG/bird_$db|" $AO_DIR/.env
  before=$(chats); t0=$(date +%s)
  (cd $AO_DIR && uv run --no-sync alembic upgrade head >/dev/null)
  (cd $AO_DIR && uv run --no-sync python -m auto_ontology.ingestion_service > $OUT/auto_ontology/$db.ingest.log 2>&1 &)
  until grep -qE "ingest: (finished|failed)" $OUT/auto_ontology/$db.ingest.log 2>/dev/null; do sleep 3; done
  pkill -f auto_ontology.ingestion_service || true
  grep -q "ingest: finished" $OUT/auto_ontology/$db.ingest.log || { print "ingest failed: $db"; exit 1; }
  (cd $AO_DIR && uv run --no-sync python -m auto_ontology.semantic --database-name bird_$db)
  t1=$(date +%s); after=$(chats)
  # results first, then metadata: score.py counts a database only when both exist
  uv run --no-project --with "psycopg[binary]" python $HERE/auto_ontology/export.py $PG/$store $OUT/auto_ontology/$db.json
  print "{\"llm_calls\": $((after - before)), \"seconds\": $((t1 - t0))}" > $OUT/auto_ontology/$db.meta.json
  print "auto_ontology $db: $((after - before)) LLM calls, $((t1 - t0))s"
done
