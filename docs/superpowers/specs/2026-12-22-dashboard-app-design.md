# Dashboard as an app and a demo

Status: approved on 2026-12-22. Option B, all four stages in order, with every suggested answer below. Based on 0.18.0 (`524475b`).

**Recommendation: option B.** Turn the dashboard into a graph-first web app shipped inside the Python package, with no npm build. One new command, `governed-ontology start`, takes a person from their database to their graph. The public site gets a landing page, and the demo becomes a page of its own. Work is in stages, and each stage can be released alone.

## Goal

1. Someone who opens the demo understands within one screen what is special here: the same graph, different per role and per date.
2. Someone with a PostgreSQL database runs one command and sees their own data in the same app.
3. Neither goal weakens the rule that the database decides every row.

## Current state

Measured on 2026-12-22 with the released 0.18.0 on a Linux VM: a fresh AGE container, the synthetic shop, and a headless browser at 1440 x 900.

### From `pip install` to your own graph

| # | Step | Friction |
| --- | --- | --- |
| 1 | `pip install governed-ontology` | |
| 2 | Set `ANTHROPIC_API_KEY`, or find `--no-llm-describe` | Without either, `quickstart` stops with an error that names both ways out |
| 3 | `governed-ontology quickstart --dsn ... --schema ... --graph ...` | Took under 1 second on the tiny shop. Its last lines offer `claude mcp add` and never mention the dashboard |
| 4 | `governed-ontology dashboard --dsn ... --graph ...` | The graph name is required again. No browser opens |
| 5 | Open `http://127.0.0.1:8765` | |
| 6 | Pick a role in View as | Needed when the login is a superuser (see below) |

So: three commands, one key or flag, and two manual steps. The one-command Docker demo shows only the sample shop, as a static copy.

### Login and roles today

- There is no login. The page acts as the DSN's database user. Any process on the same machine can call it, because the required header is a fixed value that guards against other websites, not other local users.
- View as uses `SET LOCAL ROLE`, so it works only for roles the DSN's user belongs to.
- It binds to 127.0.0.1 with no option to change that. A container's published port therefore cannot reach it, and the Helm chart does not run it.

### Problems seen by running it

| Problem | Evidence |
| --- | --- |
| **Wrong first impression with an admin login** | As `postgres`, the shop shows 5 customers. The real number is 3; the other 2 are old versions. A grey note explains it, but the cards still show the wrong count. Opening an instant then fails with an error |
| **Two sections fail on plain PostgreSQL** | The README says no extension is needed, but Query and the side-by-side results return "has no Cypher" there. The guide says so; the page does not |
| **Counts cross roles** | In Time, viewing as `sales_north` still lists load statistics for Payments, which that role cannot read. Harmless while one person owns the login, not acceptable once people share a server |
| **The product is below the fold** | The live site is one page 7,281 px tall. It opens on README text. The ontology starts at 1,096 px and Time at 5,541 px, about six screens down |
| **No real graph view** | Two fixed SVG drawings: label boxes, and columns of rows. No zoom, drag, search, expand or click for detail. At most 40 vertices per label |
| **Time is a table** | Instants are rows with an Open button; comparing means two dropdowns. No slider, no playback. The graph view does not accept `known_at` |
| **The demo data is too small** | 3 customers and about 10 visible vertices. No layout can make that look like a graph |

![The live site today opens on documentation](img/2026-12-22-dashboard-app-today.png)

### Worth keeping

The JSON endpoints behind the page, side-by-side scenarios, the access matrix with audit, load history, `--export`, the strict Host check, and the rule that the page cannot write.

## Reference: NVIDIA Auto Ontology

Read at commit [`129d256c`](https://github.com/NVIDIA/auto-ontology/tree/129d256c). We take the level of polish as the bar, not its look or code.

| Topic | What it does | Source |
| --- | --- | --- |
| Launch | Clone, set seven values in `.env`, start Postgres, seed sample data from a second repository, `docker compose up -d --build`, sign in, turn on compilation. Needs a model API key | [README, Quickstart](https://github.com/NVIDIA/auto-ontology/blob/129d256c/README.md#quickstart) |
| Parts | Next.js web app, two FastAPI services, Postgres with pgvector, pgAdmin, two migration jobs | [docker-compose.yml](https://github.com/NVIDIA/auto-ontology/blob/129d256c/docker-compose.yml) |
| Login | A first admin from the environment, then users, SSO and API tokens | [authentication.md](https://github.com/NVIDIA/auto-ontology/blob/129d256c/docs/authentication.md) |
| Connecting data | A form in Settings, or an environment variable. Without Vault, form passwords are stored unencrypted in its database | [connections.md](https://github.com/NVIDIA/auto-ontology/blob/129d256c/docs/connections.md) |
| Screens | Chat (the home page), data catalog, terms, discovery, graph exploration, analytics, settings | [frontend/app](https://github.com/NVIDIA/auto-ontology/tree/129d256c/frontend/app) |
| Graph | Sigma.js canvas with zoom, undo, node cards, and filters | [explorationPage](https://github.com/NVIDIA/auto-ontology/tree/129d256c/frontend/components/explorationPage) |

**What makes it feel like a product:** separate screens instead of one long page, a graph you can handle, a detail card for whatever you click, a guided connection form, and empty states that say what to do next.

**Where we can be better:** starting is lighter (one package, no model key required), and role and date are ours to show. A search of its frontend for an as-of or time-travel control found none.

## Options

Hours are working time for the coding agent that would build it, including tests and screenshots. They exclude owner review and CI queues.

| | A. Restyle the page | **B. App in the package (recommended)** | C. Full web platform |
| --- | --- | --- | --- |
| Launch | As today, plus better messages | `governed-ontology start`; Compose and Helm for teams | Compose or Helm only |
| Connect | DSN in the environment | DSN, or a form on your own machine | Connections saved on the server |
| Login | None | One-time link locally; a personal key for teams | Accounts, admin screens, SSO |
| Frontend | One HTML file | Several plain JS modules and one bundled graph library | React app built with npm |
| Graph | Current SVG, tidier | Interactive, with past instants and differences | Same as B |
| Time | A slider over the current drawing | Timeline on the main screen, playback, compare | Same as B |
| Effort | about 1 hour | **about 4 hours, in four stages** | 7 to 10 hours |
| Main cost | Still not a showpiece | One vendored library (444 kB, 139 kB compressed) | Node in every release, a user database to secure, more upkeep for one maintainer |

**Why B.** A leaves the biggest gap, the graph, unsolved. C spends most of its effort on accounts and hosting, which duplicates what PostgreSQL roles already do. B reaches comparable screens, still installs with `pip`, and still works offline. If B outgrows plain modules, its endpoints can serve a React app later.

### Choices inside B

- **Frontend:** plain JavaScript modules and CSS files in the package, no build step. An editable install and a git install keep working. A single HTML file is at its limit at 985 lines.
- **Graph library:** [Cytoscape.js](https://js.cytoscape.org/) 3.35.1, MIT, vendored with its licence and checksum. The mockup below already runs on it. Its force layout took 0.2 s for 240 nodes and 3.7 s for 1,000 (as many edges as nodes) in the headless browser. So start at about 250 nodes and expand on click.
- **Security policy:** the current page allows inline scripts. Separate files let us forbid them. Cytoscape's own small inline style is refused under the strictest policy, and the mockup still draws correctly without it.

## Main screen

![Explore: the graph in the middle, the role on top, the reason on the right, the timeline below](img/2026-12-22-dashboard-app-explore.png)

This is a low-fi mockup with made-up data. It fixes the arrangement, not the visual style.

- **View as** is the most prominent control. Changing it redraws the graph in place, so the difference between two roles is visible.
- **The timeline stays in view.** Each dot is a load, each flag a tag. Drag the handle to read a past instant, press Play to step through them, or turn on Compare for a second handle. The slider stops only at real instants, because nothing is recorded between loads.
- **Differences are drawn on the graph:** added in green, removed dashed in red, changed with an amber ring. Each also has its own shape or line, so colour is not the only signal.
- **The right panel explains access:** the grant and the row rule that let this role see the node. A plain reader gets only what the database already shows them. Node history says "added" when a row comes into the role's reach, and never hints at versions the role may not read.
- **Known at** sits in the timeline as an advanced control, with one sentence saying what it means.

The other screens are Compare roles (today's scenarios), Changes, Access, Versions, Loads and Query. Query offers SQL instead of Cypher on plain PostgreSQL. On Memgraph, which keeps no history here, the timeline is hidden with the reason.

### Start screen

```
+----------------------------------------------------------------------+
|  governed-ontology                                                   |
|                                                                      |
|  Connect to your database                                            |
|  Host [ localhost      ]  Port [ 5432 ]  Database [ app           ]  |
|  User [ nina           ]  Password [ ********     ]                  |
|  Kept in memory until you stop this server. Never written to disk.   |
|                                                    [ Connect ]       |
|  ------------------------------------------------------------------  |
|  Connected as nina. PostgreSQL 16, AGE found.                        |
|                                                                      |
|  Graphs here                                                         |
|    shopgraph    v3    loaded 2 hours ago             [ Open ]        |
|                                                                      |
|  Schemas without a graph                                             |
|    sales        14 tables    readers: sales, finance [ Build... ]    |
|                                                                      |
|  No database at hand?                          [ Open sample data ]  |
+----------------------------------------------------------------------+
```

## Launch

| Who | Command | Connection | Login |
| --- | --- | --- | --- |
| One person | `governed-ontology start` | `--dsn`, `ONTOLOGY_DSN`, or the form | A one-time link that the command opens in the browser |
| One person, no Python | `docker compose up` | `.env`, or the bundled sample | The same link, printed in the log |
| A team | The Helm chart, or `start --host 0.0.0.0 --tokens FILE` | Server configuration only | A personal key, exchanged for a session cookie |

`start` lists the graphs it finds and opens the only one directly. `quickstart` ends by printing the `start` command. `dashboard` stays as it is for scripts and `--export`.

## Keeping the governance model safe

| # | Rule | If broken |
| --- | --- | --- |
| 1 | Every read runs in a read-only transaction as the viewer's role, including specs, versions and load statistics | Counts of hidden labels leak, as in Time today |
| 2 | When the login bypasses row-level security, the app opens as the first reader role and never shows raw totals | People see old versions counted as current rows |
| 3 | Listening beyond this machine requires personal keys. The server login must pass the existing `mcp --http` check: not a superuser, no `BYPASSRLS`, `NOINHERIT` | The server's own rights become everyone's rights |
| 4 | On a team server, View as offers only roles the person's own role may switch to, checked on every request | The shared login can switch to every role, so anyone could |
| 5 | On a team server, queries that could switch role are refused, as `mcp --http` does now | A query could step outside the person's role |
| 6 | The connection form exists only on your own machine. Passwords stay in memory, out of URLs, logs and error text | A shared form could probe internal hosts or expose passwords |
| 7 | The page cannot write, except for Build if the owner approves it (question 2) | A web page could change who sees what |

Keys reuse the existing token file, which stores only hashes and takes effect when edited. Compose publishes the port on 127.0.0.1 by default.

## Demo and site

| Page | Content |
| --- | --- |
| `/` | Landing page: one sentence, one moving picture of the role and date switch, two buttons (Open the demo, Run it on your data) |
| `/demo/` | The app as a static export, with a permanent "Sample data, read only" label and a four-step tour |
| `/docs/`, `/blog/` | Quick start, comparison pages and posts, moved out of the app |

- **New sample data:** a generated shop with about 40 customers, 150 orders and 12 monthly loads. A fixed seed makes every run identical. The small shop stays for the tests and guide.
- **Old links** such as `#scenarios` and `?scenario=0` redirect to the matching screen, because the README and guide use them.
- **Limits of the static demo:** fixed roles and instants, and no free queries. Export size grows with roles times instants, so CI gets a size limit.
- **A hosted demo** with live queries can follow. It needs a server, rate limits and upkeep, so it is not in this estimate.

## Stages of option B

| Stage | Result | Effort | Proof |
| --- | --- | --- | --- |
| 1. Showpiece | New screens, graph, timeline, compare; correct counts for admin logins; SQL on plain PostgreSQL | about 1.5 hours | Browser tests on AGE and plain PostgreSQL: switch role, move the slider, compare, click a node. Each result is checked against the same question asked directly in SQL. Screenshots of every screen |
| 2. Demo site | Landing page, `/demo/`, new sample data, old links | about 40 minutes | The exported site opens with no server and no console errors. Link check. Size limit |
| 3. Your own data | `start`, one-time link, connection form, graph list, Compose file | about 45 minutes | From an empty environment: install, start, see the graph, with the steps counted. Tests that a password never reaches a log, URL or error. Wrong Host or missing key is refused |
| 4. Teams | Personal keys, limited View as, Helm | about 1 hour | Two people with different roles, and every endpoint tried for the other's rows. A superuser login refuses to start. The container's published port works |

Build from the browser adds about 30 minutes to stage 3 if approved. Browser tests add a test-only dependency, not one for users.

## Questions for the owner

| # | Question | Suggested answer |
| --- | --- | --- |
| 1 | Option A, B or C? | B, starting with stages 1 and 2, because they produce the demo |
| 2 | May the browser build a graph, meaning create tables, roles and policies? | Yes, on your own machine only, after a screen that shows who will be able to read what. Otherwise the screen shows the command to copy |
| 3 | Is a personal key enough for teams, or is SSO required? | A key first. SSO can come later through a proxy |
| 4 | Is the static demo enough, or is a hosted one with live queries needed? | Static first |
| 5 | English only, or Korean as well? | English first, with all text in one file so that Korean can be added |
