# Changelog

## 0.20.2 (2026-12-23)

- **Changed nodes stand out in the graph** (#228), on Loads and when comparing in Explore. Everything that changed has the same size and the same ring, drawn on top. A sign before the name says what happened: `+` added, `~` changed, with what changed below it, such as `status: open → shipped`, and `−` removed, with a dashed ring. The rest of the graph steps back.
- **Fix: Loads draws the load you pick** (#228). After the first drawing the graph did not change any more, while the title, the counts and the list did. 0.20.0 and 0.20.1 have this fault too.
- Loads says what is compared, such as `2026-11-01, compared with 2026-10-01`: always the last load before it that succeeded. Two buttons beside it step to the previous and the next load.
- **Loads is one picture that stays still** (#228). Every node has one place in all the loads, and the view moves only when you move it, so going from load to load shows what differs. The places come from what the picked role reads in the loads shown, and from nothing else.
- **Side by side** (#228), the other view beside **Diff**: the load before on the left, the load you picked on the right, each whole and in its normal colours. The nodes that differ have a thin ring and a name, with the old value on the left and the new one on the right. Both sides zoom and move together, and stand one above the other on a narrow screen.
- `~ 2 changed`, `+ 24 added` and `− 1 removed` are buttons that leave only that kind. On Loads, pointing at a row of the list lights up its node, and the reverse.
- Links with changed values, or that lead elsewhere now, are marked and labelled as well.
- The charts of Loads and the timeline print the number of changed rows beside its bar, and draw changed rows at the base, where loads compare.
- In the charts of Loads and the timeline, changed rows are purple. Amber was too close to the colours of two labels.
- Changes has a button that opens the comparison on the graph.
- Nothing to do after upgrading: what a role may read and what is counted are as before.

## 0.20.1 (2026-12-23)

- **The container image is in the MCP Registry** (#231), next to the PyPI package, so a client can run the MCP server with Docker and no Python. A database on your own machine is at `host.docker.internal`, not `localhost`. The entry for `uvx` is unchanged.
- **The image is built for linux/arm64 too** (#231), so it runs natively on Apple Silicon. Before, it was linux/amd64 only.
- **The commands `quickstart` prints work as pasted when you ran it with `uvx`** (#231): `start`, `claude mcp add` and `load` then begin with `uvx`. For an installed package they are as before. The next step that `ontology approve` prints and the command in the preview of `start` do the same.
- Nothing to do after upgrading: no change to the database, the spec or the token file.

## 0.20.0 (2026-12-22)

- **Access is a drawing** (#226): roles on the left, labels on the right, a line for each membership and each grant, dashed with its rule where a row rule applies. Pick a role to follow its lines; a label it has no grant on gets a lock. Click a line for the rows it gives and the audit result. It follows the timeline: a past instant shows the access of then and of now combined. The table of row counts, the audit of all roles and the rules are below it.
- **Loads shows what each load changed** (#226): added, changed and removed rows per label, counted as the picked role sees them, with failed runs marked and linked to their error. Click a load to see it on the graph, and a node for its old and new values. A label the role cannot read shows no count.
- **Fixes**: for a login that no row policy applies to, the first bar of the timeline counted old versions too. In a static copy, Access showed today's row counts at a past instant.
- The READMEs and the first page say what access per role and scheduled loads prevent and save, with the measurements behind it.
- Nothing to do after upgrading: no change to the database, the spec or the token file.

## 0.19.1 (2026-12-22)

Fixes for what a first-time user ran into (#223).

- **The app no longer prints "null"** at the top right, in `start`, in `dashboard` and on the demo site.
- **A misspelled `--schema` stops `quickstart` and `init`**, with the schemas the login can read. Before, `quickstart` certified and applied an empty graph and ended with success. It also stops when no table has a key.
- **One line instead of a traceback** for a wrong password, a host that does not resolve, an unusable graph name and a missing right. `governed-ontology --debug COMMAND` shows the traceback.
- **`quickstart` checks for the superuser that Apache AGE needs before it writes anything.** Before, version 1 was approved and then `apply` failed.
- **`quickstart` connects your agent as the reader with the most labels**, not the first by name, and says how many labels each reader reads.
- **`quickstart` prints the `load` command** for the next load. `load` always needs `--source` or `ONTOLOGY_SOURCE_DSN`, also when the source is the `--dsn` database.
- `ontology approve` and the MCP propose tools say that `apply` is followed by `load`; until then `status` reports the graph as stale.
- Docs: Python 3.11 or newer, the superuser that AGE needs, why a reader gets an empty `versions` list, and a current image tag in the Docker example.

## 0.19.0 (2026-12-22)

- **Breaking: the `claude` CLI is no longer run** (#220). `--llm-backend claude-code` and `GOVERNED_ONTOLOGY_LLM_BACKEND=claude-code` stop with a message. Use one of these instead:
  - any OpenAI-compatible endpoint, with `ONTOLOGY_LLM_ENDPOINT` and `ONTOLOGY_LLM_MODEL`, or `ANTHROPIC_API_KEY`;
  - your own Claude Code or other agent, which proposes descriptions over MCP (`mcp --allow-propose`) for you to approve.
- **The dashboard is an app** (#214): the graph as each role sees it, in a picture you can move and search. View as and a timeline change it in place, Compare shows what two instants differ in, and a click on a node says which grant and row rule let the role see it. Old links (`#scenarios`, `?scenario=0`) still open.
- **`governed-ontology start`** (#217): the app from one command, with no spec file. It asks for a connection, lists the graphs, and builds one from your tables after showing who will be able to read what. For this machine and one browser only. `docker compose up` in a clone starts it with sample data.
- **`start --tokens`, the app for a team** (#221): each person signs in with a key from `mcp-token` and sees the graph as their own database role. `app.enabled` in the Helm chart runs it.
- **No API key needed** (#216): `quickstart` works without a model. An agent connected over MCP can propose the descriptions (`propose_descriptions`), any OpenAI-compatible endpoint can write them, and `ontology show` prints a stored version as YAML.
- **[Demo site](https://workdd.github.io/governed-ontology/)** (#215): a landing page, and a market with twelve monthly loads to explore, with a tour.
- **Fixes in the dashboard** (#214): a login that no row policy applies to saw old versions counted as current rows; Query and Compare did not work on plain PostgreSQL; the load history showed what a load wrote to labels the role cannot read.
- **After upgrading**, run `governed-ontology ontology install` once per database. It adds the function behind `propose_descriptions` and, coming from 0.18.0 or earlier, completes the security fix of 0.18.1. Specs, graphs and token files need no change.

## 0.18.1 (2026-12-22)

**Security fix. Upgrade if you run `governed-ontology mcp --http` with a token file.** On such a server a person with a valid token could reach data that only another role in the same token file may read.

- **Affected**: 0.10.0 to 0.18.0, only the shared MCP server (`mcp --http --tokens`), with the graph in plain PostgreSQL or in Apache AGE.
- **Not affected**: `mcp` over stdio, the REST API (`api`), the dashboard, and readers who connect to PostgreSQL as their own login. The Neo4j and Memgraph stores do not use this path.
- **What changed**: a caller's query now runs where PostgreSQL itself refuses to change role until the query ends. The database functions that answer for a role given by name now check the role the caller acts as, not the server's login.
- **How to upgrade**:
  1. Install 0.18.1 (or its image) and restart the server.
  2. Run `governed-ontology ontology install` once per database, as the login that installed it, to renew the functions.
  3. If you revoked `TEMPORARY` on the database from `PUBLIC`, grant it to each role in the token file. The server checks this when it starts and prints the `GRANT` to run.
  4. If the server connects to a read-only replica, give it the primary's address: it refuses a replica now.

## 0.18.0 (2026-12-22)

- **Behaviour change: the past needs the access of then and of now** (#205), on every store that keeps time. Until 0.17.0 a query at a past instant (`as_of`, `known_at`) used today's label grants and the row ACL of then. So access that had been taken away stayed open in the past, and a new reader saw a label's whole history.
  - *What changes in results*: a row that moved from the north to the south is, at an instant before the move, no longer visible to the north team; nor was it to the south team. A role in both regions sees it. A reader added to a label sees no instant before the load that followed. Counts and reports at a past instant can be lower than before for such roles. Queries at the current instant do not change, nor do superusers and table owners.
  - *What to do*: run `apply --reapply` once per graph after upgrading. It replaces the policies and works out both parts for the loads you already have. `audit --as-of TIME` checks the new rule; name with `--role` a role that holds a row role, such as a member of the north team, since the default probes only the readers in the spec.
  - *If you relied on the old results*: there is no setting that brings them back, since it would reopen access that was taken away. Give the people who must read rows that moved both row roles, or run the report as a role that holds them. A reader who needs instants before it was added cannot get them by a grant; have a role that could read the label then run the report.
  - *If you applied with `--no-indexes`*: run `apply --indexes` once. The longer policy makes PostgreSQL look up the ends of each edge one by one, which is slow without the id indexes. With them, reads take about as long as before.
  - `snapshot` copies follow the same rule on the day they are made. Role membership has no history in PostgreSQL, so today's is used for both.
- **Timeline** (#207): loads, approved and applied versions and people's tags in one list, in the CLI (`timeline`), MCP, REST (`GET /v1/timeline`) and the dashboard, where Open draws the graph of an instant as the chosen role could see it, on the plain store too. Readers see it without the names of people.
- **Tags** (`tag NAME --as-of ... --note ...`): name an instant and pin it, so `prune` keeps what was valid then. A tag's name works wherever `as_of` does. On Neo4j Enterprise a tag also keeps the instant's time slice.
- **What changed between two instants** (#209, `changes --from A --to B`): vertices and edges added, removed and changed, with old and new values and counts per label, in the CLI, MCP (`changes`), REST (`GET /v1/changes`) and the dashboard, on every store that keeps time. Each side is read under the access of its instant; labels the role could not read at one of the two are named and left out.
- **Retention policy**: `prune --keep-all 7d --keep-daily 90d --keep-monthly forever` keeps every recent load, then one a day, then one a month, and tagged instants. Without `--yes` it shows which loads stay and which could no longer be read whole. The Helm chart runs it with `prune.enabled` (off by default). `--before` works as before, and now spares tagged instants.
- **Thinned instants say so**: answers at an instant that lost rows to `prune` carry a warning with the nearest whole loads; `neighbors` and `snapshot` refuse there. Before, rows were missing without a word.

## 0.17.0 (2026-12-22)

- **Scheduled loads on every store and per graph** (#200): the image includes the Neo4j driver, and the Helm chart takes `neo4j.uri` or `memgraph.uri` with logins from the Secret, a `graphs` list that gives each graph its own schedules, store and Secret, and a `timeZone`. Values files without `graphs` render the same CronJobs under the same names as before.
- **Load history**: every run of `load` is recorded in `governed_ontology.load_run` with start, end, result, error, source rows read, versions created and closed, and what started it. Failed loads are recorded, and one whose process was killed shows as `interrupted`. `load --scheduled-by CRON --time-zone TZ --max-age DURATION` records the schedule that started it; the chart passes them. Runs are visible to the login that loads and to the graph's approvers, not to readers. A login whose rights do not allow the record gets a warning and the load goes on.
- **Loads in the dashboard, and `load-history`**: per graph, fresh or stale, last success, schedule, next run and missed runs, a chart of how long runs took, failures with their errors, and the latest runs. Read only. `status` says why the latest run failed. Loads made before this release still count for the last success.
- **Dashboard errors**: when the graph's store cannot be reached, each section says why instead of "Failed to fetch".
- **First loads at the same moment**: loads of different graphs that both created `load_log` in a new database could fail with a duplicate key error in one of them; the table is now created once.

## 0.16.0 (2026-12-22)

- **Vector candidates** (`init --vector`, off by default): name-less relation candidates can be decided by a local embedding model instead of an LLM. Each value-only pair (a column whose values sit in a key) gets a similarity from a name text and a value text (type, lengths, value shapes, samples); a pair more similar than the average pair (`--vector-min-z`, default 0) whose target is not a dense integer key (`--vector-max-density`, default 0.5: a serial id contains every small count), becomes a `vector` edge with `similarity`, `name_similarity`, `value_similarity`, `z`, `embedder` and the usual `inclusion` in its evidence, for review like every inferred edge. `--vector-model hash` (default, built in), `st:<model>` (sentence-transformers, local) or `http(s)://...` (an OpenAI-compatible embeddings server you run). No LLM is called and nothing is stored. Works on PostgreSQL and MariaDB sources. On a private PostgreSQL dataset, `--naming` with the single pattern `{key}` plus `--vector` found 9 of 10 relations with none wrong, against 5 without it; on a private MariaDB dataset read as it is, 16 of 21 against 0, and no vector edge was wrong.

## 0.15.0 (2026-12-22)

- **Keys from the data** (#188): `init` gives a table that declares no primary, unique or foreign key a primary key found in its rows: a column that, in every row, is not NULL, not blank, at most 128 characters, and distinct, compared exactly as graph keys are. Names that say identifier (`id`, `uuid`, `<table>_id`, ...) are preferred, then column order. The other distinct columns become unique keys in tables of 3 rows or more. The vertex label records the evidence as `inferred: {method: data_key, ...}`, `diff` marks it `[INFERRED]`, an edge to such a key carries `target_key: from data, not declared`, and `init` warns per table. Tables over 1,000,000 rows (catalog estimate) are not scanned. A unique key found only in the data does not make its table the owner of a key name for a bare `{key}` pattern. `--no-keys-from-data` turns it off. On a private MariaDB export with no declared keys, `init` went from 0 vertices and 0 of 21 relations to 33 vertices and 15 of 21 with a hand-written naming file, none wrong.
- **Blank strings are not values** (#186): the relation check skips `''` and whitespace-only strings in string columns, as it skips NULL, so a column of `''` no longer links to a key that holds one `''`, and `''` no longer pulls a real relation below the threshold.
- **Self-references that copy their own key** (#191): a candidate from a table to itself is rejected when the column equals its own row's key in at least half of the rows where it has a value (`infer.same_row_share`).
- **Faster `init --infer`** (#193): without `--llm`, name-less candidates are counted but their values are not read, since nothing could accept them; `init` prints the count instead of one line per candidate. The value check runs as a semi-join on PostgreSQL and MariaDB, so a key without an index is no longer scanned once per value. Measured: 84 s to 1.6 s on a private MariaDB dataset over an SSH tunnel, 10.3 s to 0.6 s on BIRD dev, with the same relations found.

## 0.14.0 (2026-12-22)

- **Neo4j store, second phase** (#58): `as_of` and `known_at` work on `store: neo4j`. Neo4j privileges cannot filter by time, so a query at a past instant reads a time slice: a Neo4j database holding the versions valid then (with the row policies' `known_at` rules), under their current label names, with each reader's privileges copied from the graph's database. Readers see each version under its own `_acl`, as in the other stores. Slices are built on first use, shared by every instant that selects the same versions, rebuilt after a load, dropped by `apply` and beyond `GOVERNED_ONTOLOGY_NEO4J_SLICES` (default 4); an instant at or after the last change reads the graph itself. `audit --as-of` probes the slice. Needs Enterprise Edition and a login that may create databases (`admin` can). `renamed_from` works: `apply` records the renames on the graph's marker before it moves a row, refuses loads, readers and source-revoke grants until that version's `apply_log` row commits, and finishes the recorded renames when run again; it never merges two labels that both hold rows. `snapshot --target NAME` creates Neo4j database `NAME` with the spec's privileges; `prune` deletes closed versions and their edges; `simulate` runs a neo4j spec in throwaway plain PostgreSQL graphs, so Neo4j is not written; metrics read the caller's rows into temporary tables and run the plain store's SQL. Still not on this store: the `sql`, `neighbors` and `paths` tools, and row ACLs on edges. Test containers are named `go-test-*`.

## 0.13.0 (2026-12-22)

- **MariaDB and MySQL sources**: `--source mysql://user:password@host:3306/database` (or `mariadb://`) reads the source from MariaDB or MySQL through PyMySQL (`pip install 'governed-ontology[mariadb]'`); the graph stays in PostgreSQL, Neo4j or Memgraph. `init`, `grants`, `load`, `impact`, `simulate` and `quickstart` read tables, columns, primary, foreign and unique keys from `information_schema`, and readers from `mysql.tables_priv`, `mysql.db` and `mysql.columns_priv` (host dropped, global privileges and the login left out). A database is a schema, `--schema` defaults to the DSN's, and several databases work like several schemas. Types are stored under PostgreSQL names so type families match; relation checks compare strings with `BINARY`, so a case-insensitive collation cannot accept a relation whose graph keys would not match. A login that cannot read the `mysql` grant tables gets a warning, its readers are reported as not confirmed, and `load` revokes nothing on them. Tested in CI on MariaDB 11.4.

## 0.12.0 (2026-12-22)

- **Memgraph store** (`store: memgraph`, #59): the graph lives in Memgraph Enterprise and its label privileges enforce access, while the spec, approval, the load log and role membership stay in PostgreSQL, as in the neo4j store. `apply` writes one Memgraph user per reading PostgreSQL role with `MATCH` and `READ` on the labels and edge types it reads (`MATCHING EXACTLY`), GRANT only, and grants the login `IMPERSONATE_USER` on them. Row ACLs are refused for this store: Memgraph's privileges cannot test a property's value. Memgraph Community has no privileges or impersonation, so `apply` refuses it. This project could not measure the Enterprise privileges (they need a licence key, and the Enterprise terms forbid publishing evaluation results), so `apply` probes the graph as every reader before its privileges are used and fails if any reader sees more than the spec gives it. Queries run in an explicit read transaction that is rolled back, since Memgraph ran writes sent in a read session outside one, and `CALL` is refused. A new demo, `demos/memgraph`, runs on Community in CI. Install with `governed-ontology[memgraph]`; tested on Memgraph 3.15.0 Community. Run `ontology install` again so the metadata tools know the store.

## 0.11.0 (2026-12-22)

- **Several source schemas in one spec** (#173): `init --schema a --schema b` (or `--schema a,b`) reads tables from every schema it is given, and so do `quickstart`, `load`, `grants` and `impact` afterwards. The spec records them as `source: {schema: a, extra_schemas: [b]}`, and a label reading another schema names its table `b.table`. Declared foreign keys and inferred relations can cross schemas; naming patterns match the table name without its schema. When two schemas have a table of the same name, the second label gets its schema in front (`RefDept`). Specs without `extra_schemas` read and digest as before. A declared foreign key to a table in another schema no longer matches a same-named table in the spec's own schema.
- **`char(n)` keys** (#171): `init --infer` now compares a `varchar` or `text` column with a `char(n)` key, and `char(n)` columns of different lengths with each other. Values are compared without the padding, and `load` drops the padding from `char(n)` values, so such an edge finds its end vertex instead of being counted in `dangling_edges`. Before, a `varchar` column was never a candidate for a `char(n)` key. Upgrading: on the first `load`, rows whose `char(n)` values had padding get one new version, as their keys and properties change.

## 0.10.1 (2026-12-22)

- **`mcp` starts without a database**: when the database does not answer within 5 seconds, the stdio server starts anyway and lists the tools of every store, so MCP clients and registries (Glama) can list them. Each tool call connects again and, while the database is unreachable, fails with `cannot connect to the database: ...` and what to check, instead of a traceback at startup. The REST API answers 503 for the same case. Roles, read-only transactions and `--http` (which checks its login first) are unchanged.
- **sdist**: ships the files its bundled tests read: `demos/notes`, `docs/blog`, the bench scorer and results, the Helm chart, `server.json` and the translated READMEs. From 0.10.0's sdist, `tests/test_impact.py` could not be collected (no `demos/notes`) and five unit tests failed. A test keeps the include list in step with the demo folders the tests open.
- **glama.json** names the maintainers of the Glama listing.

## 0.10.0 (2026-12-21)

- **Demos in `demos/`**: `examples/shop` and `examples/notes` move to `demos/shop` and `demos/notes`, with an index in `demos/README.md`. Two new demos run the shop on other stores, each in one Docker command and checking every answer: `demos/postgres` (plain PostgreSQL, SQL as each role, `as_of` and `known_at`; in CI) and `demos/neo4j` (Neo4j Enterprise, Cypher as each role, history and writes out of reach; not in CI, as Enterprise needs its licence accepted). The README keeps the live demo and links to the index. The neo4j store no longer logs a server warning for every label a load looks up that does not exist yet.
- **Neo4j Enterprise store** (`store: neo4j`, part of #58): the graph lives in a Neo4j database and Neo4j's own privileges enforce access, while the spec, approval, the load log and role membership stay in PostgreSQL. `apply` writes one Neo4j role and user per reading PostgreSQL role, GRANT only (label privileges, and `n._acl IN [...]` for row ACLs); `audit` probes each role by impersonation, reports grant drift and fails on any DENY with a property condition. Closed versions move to `Label__closed`, so readers see the current graph; `as_of`, `known_at`, `snapshot`, `prune`, `simulate`, `renamed_from` and metrics are not available on it yet. Neo4j Community Edition has no roles, so `apply` refuses it. Readers' queries wait for an apply in progress and are refused after one that did not complete. The spec must say `store: neo4j`. MCP `labels`, `terms` and `definitions` work on it: run `ontology install` again to update the database functions. Install with `governed-ontology[neo4j]`; tested on Neo4j 5.26.
- **`init` drafts rules and metrics**: after the terms, Claude proposes rules, metrics and derived metrics; each is kept only when the spec still validates with it, the rest are named in notes. Drafts carry `by: llm:<model>`, and rules and metrics accept `by` like meaning does (not shown in `diff`).
- **Derived metrics**: `derived: {op: ratio | difference, of: [a, b]}` and `{op: change | growth, of: [a]}` (period over the period before). Inputs must group the same way and share `unit_field`; each row shows its `inputs`; a derived metric is listed only to roles that see all its inputs.
- **Metrics along edges**: `via: [EDGE, ...]` (up to 3) lets a metric filter and group by labels it reaches (`group_by: [Accounts.tier]`, `filter_rule: [paid, gold]`). Rows count only when the caller sees the whole path, and once per group; the metric is listed only to roles that can read every label and edge on it. Run `ontology install` again to update the database function.
- **Metric periods**: `time_grain: day | week | month | quarter | year` groups a metric by period of its `time_field`, matching PostgreSQL `date_trunc`; rows without a date are reported in `no_time_rows`. Metrics now run as one SQL statement over the label table on both stores, under the same row-level security and `as_of` as before.
- **Metrics outside MCP**: `governed-ontology metric NAME` (and `--list`) and REST `GET /v1/definitions`, `POST /v1/metric` return what the MCP tools return for the same role.
- **Governed rules and metrics** (`rules:` and `metrics:` in the spec): a rule is a condition on one label, or a combination of rules; a metric is one aggregate over one label, optionally filtered by a rule and grouped, with `unit_field` forcing per-currency totals. Both are validated before approval, versioned and diffed with the spec, followed by `impact`, listed to roles that can read their label (MCP `definitions`), and computed as the caller with `as_of` and a `since`/`until` window (MCP `metric`), reporting rows left out for a missing field (#148). Run `ontology install` again to add the database function.
- **`impact --change table.column`**: before changing a source column, see what in the applied spec (or `--spec`) depends on it: properties, vertex keys and the edges that match them, edge endpoints, row ACLs and the labels that inherit them, `valid_from`, meaning and terms, each with its reason, as a tree or `--json`. With `--source` it tells an unknown column from one no label reads; ambiguous or unknown input exits 2 (#149).
- **`simulate --spec v2.yaml`**: before approving, see per role and label how many rows the proposed spec would add or remove, edges and inherited row ACLs included. Both specs are applied to throwaway graphs, loaded from one source snapshot and read as each role, then rolled back, so the preview matches what apply then shows. Roles the login cannot act as are reported as unknown, not as zero; only approvers (or superusers) may run it (#146).
- **`sql` reads at most `max_rows + 1` rows from the server** through a server-side cursor, instead of letting the driver buffer the whole result first: a 3-million-row statement with `max_rows=3` grew the client by about 760 MB before and stays under 50 MB now (#145).
- **Path search has a work budget** (plain PostgreSQL store): `paths` stops after `max_expanded` partial paths (default 100,000, at most 1,000,000), shallowest first, and returns `incomplete: true` and `expanded` when it stopped early. Paths are ordered by depth, vertices, then edge ids, so parallel edges come back in a fixed order (#144).
- **UTF-8 everywhere**: specs, naming rules, token files and fixtures are read and written as UTF-8 whatever the locale, so Korean or Chinese meanings load on Windows (cp949) and under `LC_ALL=C` (#142). A test scans for locale-dependent file I/O, and a Windows CI job runs the unit tests with `PYTHONUTF8=0`.
- **README status** no longer names a release, and says which databases each release is tested on (#147).
- **One MCP server for a team**: `mcp --http --tokens FILE` serves streamable HTTP, and each bearer token reads as its own database role (`SET ROLE` on every tool call). `mcp-token --role R` makes a token and stores only its hash. The server refuses a login that is a superuser, has `BYPASSRLS`, inherits grants, or cannot switch to a token's role, and refuses `set_config` and `U&` escapes in queries.

## 0.9.0 (2026-12-20)

- **load checks the source schema first**: when a table or column the applied spec reads was dropped or renamed, `load` writes nothing and lists what is gone, with the re-draft steps, instead of a database traceback. Tables and columns no label reads and `exclude` does not name are reported as notes.

## 0.8.0 (2026-12-19)

- **Helm chart 0.3.0** installs this release: its `appVersion` had stayed at 0.2.2, so the chart pulled the 0.2.2 image by default. A test now keeps the two equal.
- **load follows source revocations**: before writing, `load` compares the applied readers with the source tables' `SELECT` grants. A reader that lost `SELECT` on a label's source table loses `SELECT` on the label at once, and `load` says to propose a version without it. A role that gained `SELECT` in the source is only reported, since adding a reader needs approval.
- **Helm**: an `audit` CronJob (`audit.enabled`, `AUDIT_DSN`) that fails its Job on a leak or on a grant the applied spec does not allow.

## 0.7.2 (2026-12-18)

- **MCP Registry**: listed as `io.github.workdd/governed-ontology`. `server.json` describes how a client runs it (`uvx governed-ontology mcp --graph G` with `ONTOLOGY_DSN`), and each release publishes it to the registry from GitHub Actions after the PyPI upload.
- **mcp is a dependency**: `pip install governed-ontology` is enough for `governed-ontology mcp`; the `mcp` extra still installs and adds nothing.
- **README** leads with what the tool gives an agent: MCP access to PostgreSQL limited to what the database role may read.

## 0.7.1 (2026-12-18)

- **describe**: Claude gets, for each label, the words its description must not use (other labels and their tables), so a label is no longer left undescribed because a sentence said "orders". Terms are asked to name a label only when they read it, and their expressions come as openCypher on AGE and as SQL on the plain PostgreSQL store. On the shop example every label is now described, and every drafted expression runs.
- **quickstart**: `--llm-backend` and `--llm-model`, as in `init`, so a logged-in `claude` CLI works too.

## 0.7.0 (2026-12-18)

- **quickstart**: one command from a source schema to a graph an agent can query. It drafts the spec, proposes it, approves version 1 as a separate approver role (`GRAPH_approver`, created and granted to you, or `--approver`), applies, loads, and prints a `claude mcp add` command that connects as a reader role. The two-person rule still holds: the proposer and the approver are different roles.

## 0.6.0 (2026-12-18)

- **init describes by default**: `--llm-describe` is on unless `--no-llm-describe` is given, so `init` needs Claude credentials: `ANTHROPIC_API_KEY`, `ant auth login`, or `--llm-backend claude-code` with a logged-in `claude`. Without them it stops before reading the source and says how to fix it. `anthropic` is now a dependency; the `llm` extra still installs and adds nothing.
- **examples/shop**: the shop spec has label meaning and three business terms. `demo.sh` prints the terms each role is given, and CI checks that a role gets a term only when it can read every label the term reads.

## 0.5.0 (2026-12-18)

- **Meaning and terms**: a label can carry `meaning` (a description, synonyms and a description per property), and a spec can define `terms`: business terms and metrics with a definition, an expression for agents to adapt (never run by the server) and the labels they read. `init --llm-describe` drafts both, from column comments first; with `--from-spec` it fills only empty slots and keeps reviewed text. `diff` reports them, and a term whose labels shrink is marked as widening access. The database hands them out by role: `labels` adds the meaning of labels the role can read, and the new `terms` tool and `GET /v1/terms` list only terms whose labels it can all read. A term that names a label outside its own `labels` is refused, so a hidden label's name cannot reach a role through a term. Run `governed-ontology ontology install` again to add the `terms` functions.

## 0.4.0 (2026-12-18)

- **Plain PostgreSQL store**: a graph can live in ordinary PostgreSQL tables with no extension, for managed services where AGE cannot be installed. Label tables inherit `_vertex` and `_edge` and get the same generated row-level security, history, approval and audit as on AGE. A new graph goes to AGE when the database has it and to plain PostgreSQL otherwise; `store: age|postgres` in the spec chooses. `mcp` and `api` offer read-only `sql`, `neighbors` and `paths` for such graphs; `audit` probes them in SQL, including a recursive walk. The id indexes work under the policy without a superuser step ([#61](https://github.com/workdd/governed-ontology/issues/61)).

## 0.3.0 (2026-12-18)

- **row_acl.from**: a label can take its row ACL from a parent vertex through an edge read from its own table, such as retrieval chunks from their document. A change in the parent's access starts new child versions at the next load, a child without a parent follows its own `if_missing`, and `audit` judges each child by its parent's column, not by its stored `_acl`.
- **examples/notes**: a reading group's notes and their retrieval passages; the passages take their note's access. `demo.sh` loads it three times, `audit` reports no leak, and CI checks the scenarios.

## 0.2.3 (2026-12-14)

- **load**: jsonb lists and objects are stored as agtype lists and maps, so `c.tags.seen[1]` works; they were stored as their Python repr string before.
- **prune**: edges into deleted vertex versions are found with one join per end against an indexed, analyzed list, instead of an `EXISTS` with an `OR` that scanned the list for every edge. At 1,000,000 orders it went from 920 s to 2.5 s ([#118](https://github.com/workdd/governed-ontology/issues/118)).
- **load**: versions are written a chunk of 5,000 rows per statement instead of one statement per row. A first load of 58,000 elements went from 28 s to 1.6 s ([#116](https://github.com/workdd/governed-ontology/issues/116)).
- **apply** indexes the id columns the access policy looks up by default; `--no-indexes` skips them. Without them, one order's customer as an RLS reader took 1.2 s at 10,000 orders instead of 92 ms.
- **init**: `--llm-backend claude-code` runs `--llm-naming`, `--llm` and `--llm-propose` through the local `claude` CLI and its login (for example a Claude subscription), with no API key. Tools, MCP servers and settings are off for these calls.

## 0.2.2 (2026-12-12)

- **api**: a connection is cut off 30 s after it opens, not only after 30 s without a byte, so clients sending one byte at a time cannot hold every slot for long ([#111](https://github.com/workdd/governed-ontology/issues/111)). Reads wait at most 10 s each.
- **api**: `/healthz` waits at most 3 s for the database and never queues behind another health check; it answers with the last result instead.

## 0.2.1 (2026-12-12)

Fixes from a review of the 0.2.0 changes.

- **load**: a row restored after a delete, with an old change time, could start a version that overlapped its own closed one, so one key showed twice. Versions of a key no longer start before its latest closed version ended.
- **load**: after a back-dated vertex change, an edge that began after that date pointed at no visible vertex until the load. The moved edge now starts when the version it replaces began.
- **init --from-spec**: a reviewed vertex dropped because a key or row ACL column was gone came back as a new label with every source reader and column and no row ACL. Its table is no longer drafted again.
- **api**:
  - Requests are limited: a 30 s timeout per connection, 32 at once, and health answers reused for 5 s.
  - A negative or non-numeric Content-Length is refused.
  - Without a token, only loopback Host names are served (DNS rebinding).
  - POST needs `application/json` (query) or a YAML type (propose).
  - Wrong body types and database errors return 400 instead of dropping the connection.
- **apply**: `renamed_from` fails with a message when both the old and the new label exist, instead of reporting a rename that did not happen.
- **status** notes a last load that ran from a spec file. `python -m governed_ontology.cli` offers every command. Helm pods do not mount a service account token.

## 0.2.0 (2026-12-12)

### Time and history

- **`valid_from`**: a label can name a source column with each row's change time, such as `updated_at`, and its versions start there instead of at the load. Values that cannot be used fall back to the load time and are counted under `valid_from_fallback`. `init --valid-from-column` sets it ([#90](https://github.com/workdd/governed-ontology/issues/90)).
- **`renamed_from`**: renaming a label keeps its rows, ids and history; `apply` renames the AGE label in place ([#74](https://github.com/workdd/governed-ontology/issues/74)).
- **`status`**: the last load, the applied version and a certified version waiting for apply. `--max-age` exits 1 on a stale graph, for monitoring next to the cron job that loads ([#91](https://github.com/workdd/governed-ontology/issues/91)).
- **`prune`**: delete versions that ended before a date, and the edges into them, with a dry run by default and a record in `prune_log` ([#92](https://github.com/workdd/governed-ontology/issues/92)).
- NULL foreign keys are counted as `no_relation`, apart from keys that point at no row ([#70](https://github.com/workdd/governed-ontology/issues/70)).
- `load` and `audit` without a time use the database clock ([#54](https://github.com/workdd/governed-ontology/pull/54)).

### Ontology changes

- **`init --from-spec`**: a re-draft keeps a reviewed spec's names, edge directions, row ACLs, governance and hand-added edges, matched by source table and columns. It never adds readers or properties. `exclude` lists sources to leave out, and `--strict` fails on unreviewed labels ([#73](https://github.com/workdd/governed-ontology/issues/73)).
- `apply` refuses a kept label name that now means another relationship while it holds rows, retired names included. It also takes the load lock, and a load that read an older version stops ([#82](https://github.com/workdd/governed-ontology/issues/82)).
- Readable draft names for foreign key and link-table edges ([#72](https://github.com/workdd/governed-ontology/issues/72)). Link-table edges point in column order ([#69](https://github.com/workdd/governed-ontology/issues/69)).
- Name candidates come from the schema's own naming conventions (`--naming`, `--llm-naming`), with no naming rule in the code ([#38](https://github.com/workdd/governed-ontology/issues/38)).

### Access

- `audit` always probes a throwaway role with no grant, and graph stats too ([#76](https://github.com/workdd/governed-ontology/issues/76)).

### Dashboard and demo

- **One-command demo**: `docker compose -f examples/shop/compose.yaml up` ([#94](https://github.com/workdd/governed-ontology/issues/94)).
- Scenarios side by side with `as_of` and `known_at`, a static export (`--export`) and the live demo on GitHub Pages.
- `--allowed-host` for a port-forward on another local port ([#75](https://github.com/workdd/governed-ontology/issues/75)).
- An ontology diagram laid out in columns ([#68](https://github.com/workdd/governed-ontology/pull/68)), and a `load_log` permission error told apart from an empty log ([#71](https://github.com/workdd/governed-ontology/issues/71)).

### Agents

- **REST API**: `governed-ontology api` serves the MCP tools as JSON endpoints with an OpenAPI document, as one login, with a bearer token beyond loopback ([#104](https://github.com/workdd/governed-ontology/issues/104)).
- **Agent skills**: `skills/governed-ontology-build` and `skills/governed-ontology-query` ([#95](https://github.com/workdd/governed-ontology/issues/95)).

### Deployment

- **Container image** with the CLI, REST API and MCP server, pushed to `ghcr.io/workdd/governed-ontology` on release, and a **Helm chart** (`charts/governed-ontology`) for the API and the load and freshness CronJobs ([#105](https://github.com/workdd/governed-ontology/issues/105)).
- `governed-ontology --version`.

### Project

- A benchmark against NVIDIA Auto Ontology on 70 BIRD databases (`bench/`).
- The AGE-specific code sits behind a `GraphBackend` interface, ahead of other graph stores ([#67](https://github.com/workdd/governed-ontology/pull/67)).
- Korean walkthroughs of point-in-time loading and access control (`docs/load-and-time.md`, `docs/access-control.md`).
- ruff in CI. The test fixture no longer leaves a Docker volume behind.

## 0.1.0 (2026-12-10)

First release: specs drafted from a source schema and its grants, generated row-level security for every Cypher shape, valid-time and transaction-time versions, approved ontology versions enforced by triggers, `audit`, the MCP server and the dashboard.
