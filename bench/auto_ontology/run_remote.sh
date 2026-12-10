#!/bin/bash
# The run_auto_ontology.sh used for the BIRD train databases, on a separate Linux machine.
# Differences: bash; Auto Ontology's store databases on their own pgvector server (55461), the
# BIRD databases on the AGE server (55460); the model proxy stays on the machine signed in to
# `claude` and is reached through `ssh -R 8899`. It records each database's start and end time,
# and auto_ontology/count_calls.py counts the LLM calls from the proxy log afterwards.
# It starts and stops only its own ingestion service, on 127.0.0.1:3012 (INGESTION_HOST is a
# one-line patch to Auto Ontology's ingestion_service/__main__.py, which binds 0.0.0.0).
#   ./run_remote.sh db ...      (from $HOME/governed-ontology-bench, with ao/, bin/uv, venv/ set up)
set -e
B=$HOME/governed-ontology-bench
export UV_CACHE_DIR=$B/uv-cache UV_PYTHON_INSTALL_DIR=$B/uv-python
UV=$B/bin/uv
SRC=postgresql://postgres:bench@127.0.0.1:55460
STORE=postgresql://postgres:bench@127.0.0.1:55461
OUT=$B/results/auto_ontology
mkdir -p $OUT
for db in "$@"; do
  [ -f $OUT/$db.meta.json ] && continue
  store=ao_$db
  psql $STORE/postgres -qc "DROP DATABASE IF EXISTS $store WITH (FORCE)" -c "CREATE DATABASE $store"
  psql $STORE/$store -qc "CREATE EXTENSION IF NOT EXISTS vector"
  sed -i -e "s|^POSTGRES_DATABASE=.*|POSTGRES_DATABASE=$store|" -e "s|^CONNECTION_STRINGS=.*|CONNECTION_STRINGS=$SRC/bird_$db|" $B/ao/.env
  t0=$(date +%s.%N)
  cd $B/ao
  .venv/bin/alembic upgrade head >/dev/null
  # only the service started here is stopped: another Auto Ontology runs on this machine
  INGESTION_HOST=127.0.0.1 INGESTION_PORT=3012 .venv/bin/python -m auto_ontology.ingestion_service > $OUT/$db.ingest.log 2>&1 &
  pid=$!
  until grep -qE "ingest: (finished|failed)" $OUT/$db.ingest.log 2>/dev/null || ! kill -0 $pid 2>/dev/null; do sleep 3; done
  kill $pid 2>/dev/null || true; wait $pid 2>/dev/null || true
  if ! grep -q "ingest: finished" $OUT/$db.ingest.log; then echo "ingest failed: $db"; continue; fi
  if ! .venv/bin/python -m auto_ontology.semantic --database-name bird_$db > $OUT/$db.semantic.log 2>&1; then
    echo "semantic failed: $db"; continue; fi
  t1=$(date +%s.%N)
  $B/venv/bin/python $B/export.py $STORE/$store $OUT/$db.json
  printf '{"t0": %s, "t1": %s, "seconds": %d}\n' $t0 $t1 $(python3 -c "print(round($t1-$t0))") > $OUT/$db.meta.json
  echo "auto_ontology $db: $(python3 -c "print(round($t1-$t0))")s"
done
