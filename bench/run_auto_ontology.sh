#!/bin/zsh
# Run NVIDIA Auto Ontology (ingest + compile) on each loaded BIRD database and keep its relations.
#   bench/run_auto_ontology.sh RESULTS_DIR db ...
# Needs the local runner ao.sh (PostgreSQL on 5544, model proxy on 8899 with AO_EMBED=bge-m3).
set -e
OUT=${1:A}; shift
AO_SH=${AO_SH:-$HOME/.claude/skills/auto-ontology/scripts/ao.sh}
LOG=${AO_CALL_LOG:-$HOME/symphony/_workspace/ao/runs/calls.jsonl}
mkdir -p $OUT/auto_ontology
for db in "$@"; do
  before=$(grep -c '"kind": "chat"' $LOG 2>/dev/null || echo 0)
  t0=$(date +%s)
  zsh $AO_SH ingest bird_$db
  zsh $AO_SH compile bird_$db
  t1=$(date +%s)
  after=$(grep -c '"kind": "chat"' $LOG 2>/dev/null || echo 0)
  zsh $AO_SH report bird_$db $OUT/auto_ontology/$db.json > /dev/null
  print "{\"llm_calls\": $((after - before)), \"seconds\": $((t1 - t0))}" > $OUT/auto_ontology/$db.meta.json
  print "auto_ontology $db: $((after - before)) LLM calls, $((t1 - t0))s"
done
