---
name: governed-ontology-build
description: >-
  Build and maintain a graph on Apache AGE or plain PostgreSQL from a PostgreSQL source with governed-ontology:
  draft the spec, review it, propose and get it approved, apply, load on a schedule, audit
  who sees what, rename labels, re-draft after schema changes, and prune old history. Use when
  asked to set up, change, load, check or troubleshoot a governed-ontology graph.
license: Apache-2.0
---

# Building a governed-ontology graph

governed-ontology turns tables into vertex labels and foreign keys into edge labels, carries the
source's SELECT grants over as each label's readers, keeps a version of every changed row, and
lets PostgreSQL enforce who may read what. The spec (a YAML file) is the single source of truth;
the database only accepts a spec version that someone other than its proposer approved.

Commands read `ONTOLOGY_DSN` (the PostgreSQL where the graph lives, with or without AGE) and `ONTOLOGY_SOURCE_DSN` (the relational
source) unless `--dsn` and `--source` are given. Run `governed-ontology <command> --help` before
using an option you have not seen here.

## The workflow

0. **Just trying it?** `governed-ontology quickstart --schema SCHEMA --graph GRAPH` runs steps 1 and 3 to 7 in one
   command, skipping the review, and approves version 1 on the user's behalf. Use it only when the user wants a first look, and say
   that one person certified the version.
1. **Draft.** `governed-ontology init --schema SCHEMA --graph GRAPH -o ontology.yaml`.
   - `--llm-naming` lets Claude read the schema's naming conventions once and adds relations that
     have no foreign key; every candidate must pass a value inclusion check.
   - `--valid-from-column updated_at` starts each row's versions at that column instead of the load time.
   - It drafts what labels and properties mean and business terms on them by default, from column
     comments first, when a model is configured: `ONTOLOGY_LLM_ENDPOINT` and `ONTOLOGY_LLM_MODEL` for any
     OpenAI-compatible endpoint, or `ANTHROPIC_API_KEY`. Without one the texts stay empty; the
     `governed-ontology-describe` skill fills them in later through a proposal. `--no-llm-describe` skips it.
     Reviewed text is kept on re-drafts; only empty slots are filled.
   - Read every warning it prints. A role that can read only some columns is not mapped: RLS hides
     rows, not properties.
2. **Review with the user.** Show the draft. Decide with them: label names, edge directions,
   `governance.approvers` and `min_approvals`, `row_acl` (which column decides the role that sees a
   row), and `policy.vle_roles` (roles trusted with variable-length paths and graph stats).
   Read every `meaning` and `terms` entry: they reach agents as fact. A term is shown only to roles that
   can read all its `labels`; if the spec refuses a term for naming a label it does not list, add that label.
   Never add readers the source does not grant; `grants` reports drift.
3. **Install once.** `governed-ontology ontology install`.
4. **Propose.** `governed-ontology ontology propose ontology.yaml`. Read the diff it prints:
   `[ACCESS WIDENED]` lines and any "apply will refuse" warning go to the user before approval.
5. **Approve.** A different role, one of the approvers, runs
   `governed-ontology ontology approve --graph GRAPH --version N`. You cannot approve your own
   proposal; do not try to get around this, and do not approve on the user's behalf unless they
   are logged in as an approver and asked you to.
6. **Apply.** `governed-ontology apply --graph GRAPH --indexes` creates the labels and the access
   policy, in one transaction with the record of the apply.
7. **Load.** `governed-ontology load --graph GRAPH` (`--as-of` for a past instant). Loads only move
   forward. Read the stats: `dangling_edges` are keys that point at no row, `no_relation` are NULL
   keys, `valid_from_fallback` are change times that could not be used.
8. **Audit.** `governed-ontology audit --graph GRAPH` queries as each reader and compares with the
   spec. Exit code 2 means a leak or a grant drift: stop and report it.

## Keeping it running

- **Schedule:** run `governed-ontology load --graph GRAPH --scheduled-by "0 2 * * *" --max-age 26h`
  from cron (or the Helm chart) and `governed-ontology status --graph GRAPH --max-age 1d` from
  monitoring. `governed-ontology load-history` shows the next run, freshness and failures. `status` exits 1 when the graph was never loaded, the last load is too old, or a
  version was applied after the last load.
- **Schema changed:** `init ... --from-spec ontology.yaml -o ontology-v2.yaml --strict` keeps the
  reviewed names, directions, row ACLs and governance, matches labels by source table and columns,
  and never adds readers or properties. Put tables to leave out under `exclude`. Then propose,
  approve and apply as above.
- **Rename a label:** give it the new name and `renamed_from: OLD_NAME`. Apply renames it in place
  and keeps its rows and history. A rename may not change the source, key or endpoints.
- **Never reuse a label name for another relationship.** `propose` warns and `apply` refuses when a
  label that holds rows would point at another table, key or pair of endpoints. Use a new name.
- **Retention:** `governed-ontology prune --graph GRAPH --before DATE` counts the versions that
  ended before DATE; add `--yes` only after the user agrees, because queries as of an earlier time
  lose them.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `apply` says there is no certified version | The version was proposed but not approved by enough approvers: `ontology status --graph GRAPH` |
| `apply` refuses a kept label name | The label changed meaning while it holds rows: give the new relationship a new name |
| `load` refuses an as_of | It must be later than the last load; omit `--as-of` to use the database clock |
| `load` says a version was applied after it read the spec | Run the load again |
| A reader sees nothing on a label | Not a reader of that label, or the row ACL role does not match: check with `audit --role ROLE` |
| Variable-length paths are denied | Intended for roles not in `vle_roles`: AGE's path functions ignore row-level security |

Details: docs/guide.md, docs/security.md, and in Korean docs/load-and-time.md and docs/access-control.md.
