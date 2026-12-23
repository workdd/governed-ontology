# governed-ontology

<!-- mcp-name: io.github.workdd/governed-ontology -->

**English** | [한국어](https://github.com/workdd/governed-ontology/blob/main/README.ko.md) | [简体中文](https://github.com/workdd/governed-ontology/blob/main/README.zh-CN.md)

[![test](https://github.com/workdd/governed-ontology/actions/workflows/test.yml/badge.svg)](https://github.com/workdd/governed-ontology/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](https://github.com/workdd/governed-ontology/blob/main/LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Apache AGE](https://img.shields.io/badge/Apache%20AGE-1.6%20on%20PG16-336791)
![Status](https://img.shields.io/badge/status-alpha-orange)
[![governed-ontology MCP server](https://glama.ai/mcp/servers/workdd/governed-ontology/badges/score.svg)](https://glama.ai/mcp/servers/workdd/governed-ontology)

**Connect AI agents to your PostgreSQL through MCP, and they see only what their database role may read.** One command turns a schema into a governed graph: who may see each node, what it looked like on any date, and who approved each change.

## What it prevents and saves

| | Without it | With it | See it |
| --- | --- | --- | --- |
| Access per role | Row-level security on Apache AGE's label tables alone: [4 of 5 kinds of Cypher query](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#why-the-access-policy-is-generated) return data the role may not read | All 5 are blocked or denied. The audit of the example shop: [0 of 16 probes leak](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#try-it-in-five-minutes) | [Access](https://workdd.github.io/governed-ontology/demo/#access) |
| Scheduled loads | Each load overwrites the last, and what a report was based on is gone; or every date is kept as a full copy | Past dates stay readable: over 8 loads, [every instant checked matched a copy of the source](https://github.com/workdd/governed-ontology/pull/204), for 3 roles. A load where 1% of orders, payments and reviews changed [adds 1.7 MB to a 133 MB graph](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#keeping-and-reading-past-instants), one with no change 0 MB | [Loads](https://workdd.github.io/governed-ontology/demo/#loads) |

**[Live demo](https://workdd.github.io/governed-ontology/demo/)**: one graph as different roles see it, on any date. No database at hand? In a clone of this repository, `docker compose up` starts the app with sample data.

<p align="center"><img src="https://raw.githubusercontent.com/workdd/governed-ontology/main/docs/img/hero.svg" alt="The same Cypher query returns different rows for sales_north, is denied for support, and returns January's names with as_of" width="100%"></p>

## Compared with NVIDIA Auto Ontology

Auto Ontology drafts a semantic layer and answers questions over SQL; governed-ontology controls who sees what in a graph, at which date, and who approved it.

| 70 public [BIRD](https://bird-bench.github.io/) databases, foreign keys removed | governed-ontology | Auto Ontology |
| --- | --- | --- |
| Keys found, of 637 | 418 (66%) | 303 (48%) |
| LLM calls | 70 | 2,770 |

Auto Ontology's calls also write terms and descriptions, so the call counts compare cost, not the same work. Each tool ran once, with Auto Ontology at a commit before v1.4.0.

**[Full comparison, figures and where each is stronger](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md)** ([on the site](https://workdd.github.io/governed-ontology/comparison-auto-ontology.html))

## Quick start

```bash
pip install governed-ontology
governed-ontology quickstart --dsn postgresql://user:password@host/db --schema public --graph mygraph
governed-ontology start --dsn postgresql://user:password@host/db      # look at it in the browser, as each role
# connect an agent: quickstart prints this line filled in
claude mcp add mygraph -e ONTOLOGY_DSN='postgresql://...' -- governed-ontology mcp --graph mygraph --allow-propose
# then, in Claude Code, ask: fill in the descriptions for mygraph
```

Python 3.11 or newer is needed: on an older one, pip says only `No matching distribution found`. `uv tool install --python 3.12 governed-ontology` ([uv](https://docs.astral.sh/uv/)) brings its own Python.

No API key is needed: your own agent proposes the descriptions, and you approve them. To have a model write them during `quickstart` instead, set `ANTHROPIC_API_KEY`, or `ONTOLOGY_LLM_ENDPOINT` and `ONTOLOGY_LLM_MODEL` for any OpenAI-compatible endpoint, including one you run locally ([details](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#which-model-writes-the-descriptions)).

Prefer the browser? `governed-ontology start` alone asks for the connection, shows who will be able to read what, and builds the graph from there ([details](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#start-on-your-own-machine)).

Plain PostgreSQL is enough, with no extension to install. The login must be able to create a schema and a role (or pass `--approver`). Where the Apache AGE extension is installed, building the graph takes a superuser; reading it does not. The roles that hold `SELECT` on your tables become the graph's readers.

## Pick by goal

`quickstart` is enough to try it. Open a row only when you need it.

| Goal | What to do | Details |
| --- | --- | --- |
| PostgreSQL only | Nothing to choose. With the Apache AGE extension you query in Cypher, without it in read-only SQL | [Without AGE](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#without-age-plain-postgresql) |
| Neo4j | `store: neo4j` in the spec. Enterprise only | [Neo4j Enterprise](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#neo4j-enterprise) |
| Memgraph | `store: memgraph` in the spec. Enterprise only, label-level access, current graph only | [Memgraph Enterprise](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#memgraph-enterprise) |
| The source is MariaDB or MySQL | `pip install 'governed-ontology[mariadb]'` and `--source mysql://...` | [MariaDB and MySQL sources](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#mariadb-and-mysql-sources) |
| An old database with no declared foreign keys | `init --llm-naming` (Claude reads the naming), or `init --vector` with no LLM | [Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations), [`--vector`](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#vector-candidates-no-llm) |
| Questions about a past date | `as_of` for what was true then, `known_at` for what was loaded by then | [Past instants](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#keeping-and-reading-past-instants), [Access and versions](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#access-and-versions-at-a-glance) |
| Changes need approval | Run `init`, `propose`, `approve`, `apply` and `load` one at a time, with real reviewers | [Step by step](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#step-by-step-on-your-own-database) |
| A team or a service uses the graph | `start --tokens` opens the app and `mcp --http` serves agents, each person as their own role. `api` for REST | [The app for a team](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#serve-a-team), [Team server](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#one-server-for-a-team-http), [REST API](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#use-it-from-a-service-rest-api) |
| Load on a schedule and watch it | Cron, systemd or the Helm chart runs `load`, each graph on its own schedule. The app and `load-history` show the next run, freshness, how long loads take and what failed | [Scheduled loads](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#loading-on-a-schedule), [example with sample data](https://workdd.github.io/governed-ontology/demo/#loads) |
| Deploy it | A container image, and a Helm chart for the app, the REST API and scheduled `load`, `status` and `audit` | [Deploy](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#deploy-container-and-helm), [Commands](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#commands) |

**Status: alpha.** Tested in CI on PostgreSQL 16 with AGE 1.6.0, and on PostgreSQL 17 without AGE. Superusers, table owners and roles in `vle_roles` see the whole graph, and readers can still see catalog metadata such as label names: [threat model](https://github.com/workdd/governed-ontology/blob/main/docs/security.md#threat-model). Found a way around it? See [SECURITY.md](https://github.com/workdd/governed-ontology/blob/main/SECURITY.md).

## Documentation

| | |
| --- | --- |
| [Guide](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md) | Walkthrough, stores and sources, the ontology spec, relation inference, commands, dashboard, MCP, REST, deployment |
| [Access control and versioning](https://github.com/workdd/governed-ontology/blob/main/docs/security.md) | Every Cypher path that plain RLS leaves open, how access is taken away, governance rules, architecture, limits |
| [Demos](https://github.com/workdd/governed-ontology/tree/main/demos) | The shop on each store, and chunks that follow their document's access |
| [Agent skills](https://github.com/workdd/governed-ontology/tree/main/skills) | `governed-ontology-build`, `governed-ontology-describe` and `governed-ontology-query` for Claude Code |
| [Benchmark](https://github.com/workdd/governed-ontology/blob/main/bench/README.md) | How the BIRD comparison is run and scored |
| [Design notes](https://github.com/workdd/governed-ontology/blob/main/docs/design.md) | In Korean |

## Development

```bash
uv sync
uv run pytest        # integration tests start apache/age:release_PG16_1.6.0 in Docker
uvx ruff check src tests
```

## License

Apache-2.0
