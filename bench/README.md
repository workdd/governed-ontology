# Relation discovery benchmark: BIRD

How well do governed-ontology and NVIDIA Auto Ontology find the relations a
schema does not declare?

## Result

<p align="center"><img src="agreement.svg" alt="637 declared keys in 70 BIRD databases: found by both 249, governed-ontology only 169, Auto Ontology only 54, missed by both 165" width="100%"></p>

| 70 databases, 637 keys | governed-ontology `--llm-naming` | NVIDIA Auto Ontology |
| --- | --- | --- |
| Keys found (recall) | 418 (66%) | 303 (48%) |
| Precision | 93% | 89% |
| Wrong edges | 31 | 37 |
| LLM calls | 70 | 2,770 |
| Time | 12 min | 152 min |

<p align="center"><img src="recall_scatter.svg" alt="Recall per database: governed-ontology higher on 31, equal on 30, Auto Ontology higher on 9" width="100%"></p>

- governed-ontology found more of a database's keys in 31 databases, Auto Ontology in 9, and they tied in 30 (19 of them at 100% for both).
- Where governed-ontology falls short, it is mostly one of three cases:
  - **The target is not a key.** governed-ontology links only to a primary or unique key. In hockey, `master` has no primary key (241 rows have no `playerid`) and `coaches.coachid` is one column of a composite key. It found 0 of hockey's 40 keys; Auto Ontology found 7.
  - **Composite keys**, such as `coaches (year, tmid) -> teams` in hockey and `(product_id, region)` in superstore.
  - **Columns named after their own table**, such as `customer.c_nationkey -> nation.n_nationkey` in retails.

  `--llm-propose` handles composite keys and names that patterns cannot describe. It was measured on dev only (below).
- 165 keys were missed by both tools.
- Wrong edges are relations that are not declared keys. Some are real but undeclared, such as `tags.wikipostid -> posts.id` in codebase_community, which both tools proposed.
- Auto Ontology's calls also write terms, metrics and descriptions that governed-ontology does not make, so the call counts compare cost, not the same work.

Every database: [agreement_per_db.svg](agreement_per_db.svg).

### All arms, on dev

On the 10 dev databases all four arms ran. Precision, recall and F1 per arm: [relations.svg](relations.svg) and [recall_per_db.svg](recall_per_db.svg).

| Arm | Recall | Precision | LLM calls |
| --- | --- | --- | --- |
| governed: LLM naming | 0.88 | 0.93 | 10 |
| governed: LLM naming + LLM judge | 0.88 | 0.93 | 367 |
| governed: `--llm-propose` | 0.89 | 0.93 | 68 |
| NVIDIA Auto Ontology | 0.74 | 0.89 | 388 |

### The package's own calls

The arms above sent the prompts through a local proxy. `naming-cc` and `judge-cc` ran the same arms through the package's `ClaudeNamer` and `ClaudeJudge`, on the 10 dev databases that are loaded. They used `--llm-backend claude-code`, which 0.19.0 removed, so these two arms can no longer be run; the figures stay as measured.

| Arm | Relations found | Same as the proxy run | LLM calls | Failed calls |
| --- | --- | --- | --- | --- |
| naming-cc | 68 (proxy: 69) | 68 | 10 | 0 |
| judge-cc | 69 (proxy: 69) | 69 | 369 | 0 |

The one difference is a relation in thrombosis_prediction that the naming arm found through the proxy and not through Claude Code; the judge arm found it both ways.

Load and query times as a graph grows: [scale/](scale/README.md).

## Setup

| | |
| --- | --- |
| Data | [BIRD](https://bird-bench.github.io/) dev (11 databases) and train (the 60 of 69 whose SQLite file is under 1 GB), loaded from SQLite into PostgreSQL with `bird_to_pg.py`. Primary keys are kept; foreign keys are dropped |
| Ground truth | The foreign keys the SQLite files declare (`results/truth/`) |
| Scored | Every database both arms finished: 70, 637 column pairs. `european_football_2` (dev) is excluded: its Auto Ontology run was stopped on the 16 GB test machine for memory. The other arms ran on dev only |
| LLM | Claude Opus 5.5 through one local OpenAI-compatible proxy (`claude -p`), the same for every arm |
| Embeddings | BGE-M3, 1024-d, zero-padded to Auto Ontology's 2048-d column (cosine is unchanged) |
| Auto Ontology | Commit `3997bd8`. `ingest` then `compile`; its foreign keys and semantic foreign keys both count as found |

| Arm | Command |
| --- | --- |
| governed: LLM naming | `init --llm-naming` |
| governed: LLM naming + LLM judge | `init --llm-naming --llm` |
| governed: `--llm-propose` | `init --llm-propose` |
| NVIDIA Auto Ontology | `ingest` + `compile` |

`results/sets.json` lists which databases are dev and which are train.

## Scoring

A relation counts as column pairs (child.col, parent.col); a composite key
gives one pair per column. Direction is ignored. Precision, recall and F1 are
summed over the scored databases. Declared foreign keys are an incomplete truth: a
real but undeclared relation counts against precision for every arm.

## Run it

The model proxy needs the `claude` CLI signed in. BGE-M3 takes about 2.5 GB of memory; on a 16 GB machine run one database at a time.

```bash
# 1. source databases and ground truth
python bench/bird_to_pg.py BIRD_DIR postgresql://postgres@127.0.0.1:5544 bench/results

# 2. model services shared by every LLM arm
uv run --no-project -p 3.12 --with sentence-transformers --with torch python bench/auto_ontology/bge_m3_server.py &
AO_CALL_LOG=ao_calls.jsonl uv run --no-project -p 3.12 --with httpx --with numpy python bench/auto_ontology/model_proxy.py &

# 3. governed-ontology arms
uv run --with httpx python bench/run_governed.py postgresql://postgres@127.0.0.1:5544 bench/results naming   # also: judge, propose, naming-cc, judge-cc

# 4. NVIDIA Auto Ontology
git clone https://github.com/NVIDIA/auto-ontology && git -C auto-ontology checkout 3997bd8e8206c074bd41e477429b77c1c21c7e98
#    install it as its README says, then in auto-ontology/.env point every model at the proxy:
#    DEFAULT_MODELS_ENDPOINT, REASONING_ENDPOINT, NON_REASONING_ENDPOINT, EMBED_ENDPOINT = http://127.0.0.1:8899/v1
#    *_MODEL = openai/claude, RERANK_ENDPOINT = http://127.0.0.1:8899/v1/rerank, plus the POSTGRES_* settings
AO_DIR=$PWD/auto-ontology PG=postgresql://postgres:local@127.0.0.1:5544 AO_CALL_LOG=ao_calls.jsonl \
  zsh bench/run_auto_ontology.sh bench/results superhero toxicology ...

# 5. score and draw
python bench/score.py bench/results                               # every arm, dev: summary.json, relations.svg, recall_per_db.svg
python bench/score.py bench/results --arms naming,auto_ontology   # two arms, every database: summary-naming-auto_ontology.json
python bench/graph_compare.py bench/results                       # agreement.svg, recall_scatter.svg, agreement_per_db.svg, graphs/
```

The train databases ran on a separate Linux machine, with the BIRD and Auto Ontology databases there and the model proxy on the machine signed in to `claude`, reached through `ssh -R 8899`. While the reverse forward is open, any process that can reach the remote machine's loopback can send requests to the proxy under the signed-in `claude` account; use a machine only you work on, and close the forward when the run ends. That run used `bench/auto_ontology/run_remote.sh` in place of step 4 (its header says how it differs), and `bench/auto_ontology/count_calls.py` counted each database's LLM calls from the proxy log afterwards.

`relations.svg` and `recall_per_db.svg` are generated by `score.py`; `agreement.svg`, `recall_scatter.svg`, `agreement_per_db.svg` and `graphs/` by `graph_compare.py`. Do not edit them. A run that recorded errors (a failed model call) is not scored, for any arm, until it is run again.

The committed dev results for Auto Ontology came from the same steps driven by a local wrapper; `bench/auto_ontology/` and `run_auto_ontology.sh` are that wrapper made self-contained.

## Graphs per database

Each database's tables and keys, every key coloured by which tool found it: [graphs/](graphs/). For example [codebase_community](graphs/codebase_community.svg), [works_cycles](graphs/works_cycles.svg) (87 keys), [hockey](graphs/hockey.svg) (composite keys).
