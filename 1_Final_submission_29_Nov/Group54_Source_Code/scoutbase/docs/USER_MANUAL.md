---
title: "Scoutbase — User Manual"
subtitle: "INF2003 Database Systems · Group 54"
---

# 1. What is in the submission

| Folder / file | Contents |
|---|---|
| `app/` | FastAPI back end (Python). `routers/` has one module per area of the app. |
| `static/` | Front end: HTML, CSS and JavaScript modules (no build step needed). |
| `sql/` | PostgreSQL schema: types, tables, foreign keys, indexes, views, functions, triggers, the AI feature view and predictions (`08_ai.sql`), the recruitment layer (`09_recruitment.sql`), security. |
| `ml/` | The AI fair-value model: feature preparation, training and evaluation (`python -m ml.train`), scoring and explanations. |
| `mongo/` | MongoDB `$jsonSchema` validators, index definitions and aggregation pipelines. |
| `etl/` | Data pipeline: download → clean → transform → load, player matching, demo data. |
| `benchmarks/` | SQL-vs-NoSQL benchmark (workloads, runner, charts, latest results). |
| `tests/` | Automated tests (pytest). |
| `data/processed/` | The cleaned datasets that the setup loads (≈160 MB, compressed). |
| `docs/` | This manual (Markdown and PDF), the diagrams and screenshots. |
| `requirements.txt` | Python packages. |
| `.env.example` | Configuration template. |
| `docker-compose.yml` | PostgreSQL 17 and MongoDB 8.0 in containers. |

# 2. System requirements

| Component | Version | Notes |
|---|---|---|
| Python | 3.10 or newer (tested on 3.11) | `python --version` |
| PostgreSQL | 15, 16 or 17 | needs the standard *contrib* extensions (`pg_trgm`, `unaccent`, `citext`, `btree_gist`, `pgcrypto`), which every normal installation includes |
| MongoDB | 7.0 or 8.0 (Community) | 6.0 also works |
| Web browser | recent Chrome, Edge, Firefox or Safari | |
| Disk / memory | ≈3 GB free disk, 8 GB RAM recommended | the two databases use ≈1.5 GB on disk |

You can run the two databases either in **Docker** (Option A, easiest) or as **native installations**
(Option B). The Python application runs on your machine in both cases.

# 3. Installation

## 3.1 Option A — databases in Docker (recommended)

1. Install **Docker Desktop** (Windows/macOS) or Docker Engine + Compose (Linux) and start it.
2. Open a terminal in the project folder (the folder that contains `docker-compose.yml`) and run:

   ```bash
   docker compose up -d
   docker compose ps          # wait until both services show "healthy" (about 30 seconds)
   ```

   This starts PostgreSQL 17 on port 5432 (user `postgres`, password `postgres`) and MongoDB 8.0 on
   port 27017 with authentication (user `root`, password `rootpw`). Data is kept in Docker volumes.
   Both databases are configured with the same 1 GB cache (PostgreSQL `shared_buffers`, MongoDB
   WiredTiger cache) for the benchmark; section 9 explains why that is not the same as equal memory.

The default `.env.example` already matches these settings. If another MongoDB already uses port 27017,
add `MONGO_PORT=27018` to `.env` (Docker Compose reads it) and use port 27018 in the three `MONGO_*_URI`
settings.

## 3.2 Option B — native installations

**PostgreSQL**

- *Windows / macOS:* install from `postgresql.org/download` (EDB installer on Windows, Postgres.app or the
  EDB installer on macOS). Remember the password you choose for the `postgres` user.
- *Ubuntu / Debian:* `sudo apt install postgresql postgresql-contrib`, then set a password:
  `sudo -u postgres psql -c "ALTER USER postgres PASSWORD 'postgres';"`

**MongoDB Community Server**

- *Windows / macOS:* install from `mongodb.com/try/download/community` (on macOS you can also use
  `brew tap mongodb/brew && brew install mongodb-community@8.0 && brew services start mongodb-community@8.0`).
- *Ubuntu:* follow the official "Install MongoDB Community Edition on Ubuntu" guide (apt repository).
- A default local installation runs **without authentication**. In that case set both MongoDB URIs in
  `.env` to `mongodb://localhost:27017` (see section 4).

## 3.3 Python environment

From the project folder:

```bash
python -m venv .venv
# activate it
source .venv/bin/activate          # macOS / Linux
.venv\Scripts\activate             # Windows (Command Prompt or PowerShell)

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

On Windows PowerShell, if activation is blocked, run once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

# 4. Configuration

Copy the template and edit it if your settings differ from the defaults:

```bash
cp .env.example .env               # Windows: copy .env.example .env
```

| Variable | Default | Meaning |
|---|---|---|
| `PG_ADMIN_DSN` | `postgresql://postgres:postgres@localhost:5432/postgres` | superuser connection, used only by the setup and the benchmark |
| `PG_DB` | `scoutbase` | database the setup creates |
| `PG_APP_USER` / `PG_APP_PASSWORD` | `scoutbase_app` / `scoutbase_app_pw` | least-privilege login used by the web app (created by the setup) |
| `PG_ANALYST_PASSWORD` | `scoutbase_analyst_pw` | read-only login `scoutbase_analyst` for tools such as DBeaver |
| `MONGO_ADMIN_URI` | `mongodb://root:rootpw@localhost:27017/?authSource=admin` | admin connection, used by the setup and the benchmark |
| `MONGO_URI` | `mongodb://scoutbase_app:scoutbase_app_pw@localhost:27017/scoutbase?authSource=scoutbase` | the web app's user (role `scoutbase_web`, created by the setup): reads everything, writes only scouting reports and the activity feed |
| `MONGO_SYNC_URI` | `mongodb://scoutbase_sync:scoutbase_sync_pw@localhost:27017/scoutbase?authSource=scoutbase` | the synchronisation worker's user (role `scoutbase_sync`): the only account that may change the collections derived from PostgreSQL (section 5.1) |
| `MONGO_DB` | `scoutbase` | database name |
| `SYNC_WORKER` | `1` | run the synchronisation worker inside the web app; `0` if you run `python -m etl.sync --watch` separately |
| `MONGO_PORT` | `27017` | host port Docker Compose publishes MongoDB on |
| `JWT_SECRET` | *(change it)* | secret that signs login tokens; use 32+ random characters |
| `JWT_HOURS` | `12` | how long a login lasts |
| `DEMO_PASSWORD` | `Scoutbase2003!` | password of the demo accounts |

*Native PostgreSQL with a different password:* change the password inside `PG_ADMIN_DSN`.
*MongoDB without authentication:* set `MONGO_ADMIN_URI`, `MONGO_URI` and `MONGO_SYNC_URI` to
`mongodb://localhost:27017`.

**Who can do what.** Row-level security in PostgreSQL enforces per-user and per-club rules (own plans, the club's shortlist,
admin-only writes) using the identity the web app puts in each transaction after checking the login
token. PostgreSQL cannot check that identity itself: whoever has the `scoutbase_app` password can act
as any user, so the policies protect against mistakes in the application's queries, not against a
leaked application password - keep `.env` private.

# 5. Building the databases

With the databases running and the virtual environment active:

```bash
python -m etl.setup_all
```

This takes about 3–5 minutes and prints each step:

| Step | What happens |
|---|---|
| 4/9 Load PostgreSQL | creates the `scoutbase` database, the roles and 34 tables (one of them split into 6 partitions), loads ≈6 million rows with `COPY`, reconciles club histories with the player profiles (section 10), then adds foreign keys, indexes, views, materialised views, functions, triggers, the recruitment layer and row-level security, and the four demo accounts |
| 5/9 Link players | matches StatsBomb players to Transfermarkt profiles (fuzzy name + nationality + club + age) |
| 6/9 Load MongoDB | creates validated collections, loads 823,553 events and 233 matches, builds indexes, runs the aggregation pipelines that derive per-match stats, style profiles and player documents, creates the web and sync users |
| 7/9 Benchmark copy | loads the same events into PostgreSQL (`bench` schema) for the SQL-vs-NoSQL comparison |
| 8/9 AI model | trains and evaluates the fair-value model (about 1 minute, section 7.1); predictions go to PostgreSQL, the model card to MongoDB, the model file to `ml/artifacts/` |
| 9/9 Demo data | Newcastle United's shortlist at several pipeline stages, two scouting reports, the transfer plan "Summer 2026 - plan A", and one Aston Villa target |

Steps 1–3 (download, clean, transform) are skipped because the cleaned data is included in
`data/processed/`. To rebuild everything from the original sources (≈1.2 GB download, internet needed):
`python -m etl.setup_all --fresh`.

The setup can be re-run at any time; it drops and rebuilds both databases - **including every shortlist, transfer plan and
scouting report users created**. To bring MongoDB's copies up to date without losing anything, use
`python -m etl.sync --full` instead (section 5.1).

## 5.1 Keeping MongoDB in step with PostgreSQL

MongoDB holds copies derived from PostgreSQL - `player_docs` (one document per player, used by the
benchmark) and `teammate_graph` (used by the benchmark's graph workload) - and links from the event data to PostgreSQL
players (`tm_id`). When an admin creates, edits, transfers, revalues or deletes a player, triggers write
the change to an **outbox table** (`sync_outbox`) in the same transaction, and a worker inside the web
app applies it to MongoDB within about a second:

- the player's documents are rebuilt from PostgreSQL (or removed when the player no longer qualifies);
- a deleted player's links are cleared everywhere, so pages fall back to the StatsBomb player page;
  **scouting reports about the player are kept** and marked "player removed";
- activity-feed entries of PostgreSQL actions travel the same way, so a MongoDB outage cannot make a
  saved change look failed: the entries are delivered when MongoDB is back.

Every step can be repeated safely, so an interrupted delivery is simply retried. The backlog is shown on
`/api/meta` (`sync`: pending, failed, last delivery, last full refresh).

```bash
python -m etl.sync --status     # backlog
python -m etl.sync              # deliver everything pending now
python -m etl.sync --full       # rebuild all derived data in place (about 15 s); reports are kept
python -m etl.sync --watch      # run the worker on its own (with SYNC_WORKER=0 in .env)
```

# 6. Running the app

```bash
python -m app                      # options: --port 8080   --host 0.0.0.0
```

Open **http://localhost:8000** in your browser. Stop the server with `Ctrl+C`.

Public data (player pages, the AI valuations, any club's squad audit and target list)
can be browsed without signing in. A club's own working data — its shortlist, transfer plans, scouting reports
and activity — is private to its staff. The home page has a one-click **"Try it as Newcastle United's
manager"** button. Demo accounts — password `Scoutbase2003!`:

| Username | Role | Club | Can do |
|---|---|---|---|
| `manager` | manager | Newcastle United | everything a club needs: shortlist (all moves, including opening negotiations and closing deals), transfer plans (owns "Summer 2026 - plan A"), scouting reports, live benchmarks |
| `scout` | scout | Newcastle United | adds targets and moves them up to *shortlisted*; writes reports; reads the manager's shared plans but cannot change them or create plans |
| `rival` | manager | Aston Villa | a different club: sees none of Newcastle's shortlist, plans, reports or activity (and vice versa) |
| `admin` | admin | – | the Admin page (create/edit/delete players, record transfers, audit log, query plans); sees all clubs' data |

New users can register from the sign-in dialog, naming the club they work for. They become a *scout* there, but
the membership is **unverified**: they can analyse the squad and build their own targets, while the club's shared
shortlist and plans stay hidden until an admin verifies them (`set_user_club()`).

# 7. Using Scoutbase

Scoutbase is a tool for a club's manager and scouts, so the interface has six tabs that follow the decision:
**Office → Squad audit → Find targets → Shortlist → Plans**, and **Reports**, plus **SQL vs NoSQL**, which compares
the two engines. Player names open the player page. Every page has an **Under the hood** button: it lists each
database query the page ran — engine, statement, parameters, rows and time in milliseconds. The **DB details**
switch next to it labels every panel with the engine that serves it and the query behind it (off by default, to
keep the pages uncluttered). The ◐ button switches between light and dark.

**Office (home).** Signed in: your club at a glance — squad value against its AI fair value, expiring contracts,
active targets and the plan's remaining budget, the three biggest needs (each opens the target finder), the
best-value targets for the biggest need, the pipeline by stage, sell candidates and the club's activity. Signed
out: what Scoutbase does, the AI model's current bargains, and the one-click demo sign-in.

**Squad audit.** Every player under contract (including those out on loan) with age, rating, role last season
(key player / rotation / squad player / fringe), market value against the AI fair value, contract and
plain-language flags (contract ending, aged 31+, injury-prone, sell-high, barely played, value falling). Above it:
the **needs analysis** — a need score from 0 to 100 for each of ten roles, built from five explained parts (quality
gap to a top-quarter side in your league, thin cover, ageing first choices, expiring contracts, injuries); the **age
profile** (age against starts, peak years shaded); **when contracts run out**; **transfer spending by season**
(spent and raised per season with the all-time totals, from one GROUPING SETS pass over every transfer); and
**sell candidates**. *Audit
another club* analyses any club (club names elsewhere in the app open this page too).

**Find targets.** Choose the role (ordered by need), the limits — maximum fee, age, league level, contract ending
within 12 months, priced below the AI range — and the priorities: a preset (*Balanced*, *Win now*, *Moneyball*,
*Build for the future*) or, under *More filters and custom weights*, six sliders. *Plays like* adds style similarity to a reference player (MongoDB). Each row
shows the price against the AI range, contract, fitness, the latest scouting-report verdict and the score as a bar
coloured by component. **+ Shortlist** adds the player to your club's pipeline.

**Shortlist.** The club's targets on a board: *Identified → Scouting → Shortlisted → Negotiating → Signed*, or
*Rejected*. Buttons offer only the moves your role may make, and the database enforces the same rules (a scout cannot
open negotiations; negotiations need a maximum fee). ✎ edits priority, role, maximum fee and notes; the history icon
shows every move, which only a database trigger can write.

**Plans.** A manager creates a transfer plan (name, formation, budget, shared or private), optionally starting
from the current squad. Click a slot for candidates from your squad, your shortlist and the market within the money
left, or place anyone (the database decides). A player from another club is a **signing**, priced at your bid, the
shortlist's maximum fee or his market value. **Leaves…** sells, loans or releases a player; a sale's fee becomes
money the plan can spend. The plan shows signings, sales, net spend, what is left, and whether it fixes the weak
spots. Changing the formation re-seats everyone in one transaction; an out-of-date page cannot overwrite a newer
version; a planned player who is later transferred elsewhere flags the plan.

**Reports.** Your club's scouting reports (MongoDB): full-text search, filters, create / edit / delete your own; each
edit keeps the previous values in a revision history. *Team* reports are read by your club's staff, *private* ones
only by you.

**Player page.** Tabs: **Recruitment** — market price against the AI range, what drives his value compared with a
typical player in the same position and league, fit for your squad, deal factors, and *who in your squad can vouch
for him* (the recursive CTE's answer, cross-checked by MongoDB's $graphLookup when DB details is on); **Value & profile** (value history with transfers, profile, momentum); **Career** (season by season,
ROLLUP totals); **Event data** (shot map, heatmap, per-90 radar, match log and his team's passing network in any match of the
log, for players in the StatsBomb matches);
**Cheaper alternatives** (similar playing style within a budget); **Scouting reports**. **+ Shortlist** (or the
target's current stage) and *Compare with…* are at the top. *About the model* opens the AI model page: accuracy
against two baselines, what drives value, calibration and the market's most mispriced players.

**SQL vs NoSQL.** The benchmark from section 9 in the app: median latency of nine questions asked of both engines
on the same data, throughput, writes, storage and the query plans that explain the differences. *Run it live*
runs any of the questions on both engines from the browser; each run is stored in MongoDB (`benchmark_runs`) and
summarised with `$group` under *Live run history*.

**Admin** (shown only to the `admin` account) is data maintenance, not part of the manager's tool: player CRUD,
atomic transfers, valuations, the audit log, database statistics and query plans. After a transfer or a player
edit it says how many transfer plans became out of date.

## 7.1 The AI fair-value model

```bash
python -m ml.train                # retrain and publish (about 1 minute)
python -m ml.train --no-publish   # evaluate only, write nothing
```

The model predicts log(market value) from 31 features engineered in the SQL view `v_player_features`: age,
position, height, foot, playing time and goals/assists over three seasons, European games, international caps,
contract length, injuries, and the level of the player's club and league. The club and league levels leave the
player's own value out, so his price cannot leak into his own prediction. Training uses scikit-learn's
`HistGradientBoostingRegressor` (median, 10th and 90th percentile models) with 5-fold cross-validation; every
stored prediction for a training player is *out-of-fold* (made by a model that never saw him). The 80% range is
widened by conformal calibration so that it covers 80% of players the model has not seen. Predictions are written
to `ai_valuations` (PostgreSQL), the model card to `ml_models` (MongoDB), the model to `ml/artifacts/`. When an admin
changes a player, the synchronisation worker re-scores him with the saved model.

# 8. Running the tests

```bash
python -m pytest -q
```

216 tests cover every API endpoint, the transfer-plan rules (budget net of sales, positions, departures, players who
change after planning, concurrent signings), the pipeline state machine and its role rules, the append-only
history, optimistic concurrency, club-scoped row-level security, the AI model (no target leakage, accuracy against
the baselines, calibrated intervals, re-scoring after an edit), validation and injection defences,
the MongoDB validators and account privileges, report revisions under concurrent edits, the PostgreSQL →
MongoDB synchronisation and behaviour during a MongoDB outage, idempotent creation, the privacy of the
activity feed, and that both engines return identical results for every benchmark query. The databases
must be built (section 5). Tests clean up after themselves (one to two minutes); before recording a demo, run
`python -m etl.seed_demo --reset`, which also clears what the tests wrote to the club activity feed.

# 9. Running the benchmark

```bash
python -m benchmarks.run --repeat 3     # about 10 minutes; or --quick for a 1-minute smoke test
```

Results go to `benchmarks/results/` (`latest.json` and five PNG charts), which the report and slides quote.
`latest.json` records the machine, the exact server versions and settings, the client drivers
and, after the run, how much memory each engine actually used - results hold for that configuration
only. Both engines are configured with the same cache size, but configured cache is not total memory:
PostgreSQL also reads through the operating system's file cache, so compare the recorded usage too.
The two engines run interleaved in random order, and every workload is checked to return identical
results in both (section 8). For fair numbers, close other heavy programs, run on mains power, and keep
the equal cache sizes from `docker-compose.yml` (for native installs, set PostgreSQL `shared_buffers` to
the size of the MongoDB WiredTiger cache).

# 10. Data quality

```bash
python -m etl.data_quality              # writes data/quality/ and prints a summary
```

- **Club history.** For 2,079 of the 91,207 players with a recorded move by the data snapshot, the
  profile's current club differs from the club of the last recorded move. Most are not errors: 1,740 are
  statuses the profile records but nobody transfers to (retired, without club), 106 moves are dated after
  the snapshot and 51 are moves between a club and its reserve or youth side. The profile is trusted for
  where a player is now and the transfers for dated history: one move is inferred from the profile's
  joined date (marked `source = 'profile'`), and 1,921 open-ended spells whose end the data cannot date
  are flagged `end_uncertain` rather than guessed. `club_reconciliation.csv` lists every case.
- **Player links.** The linker's confidence is a heuristic score, not a measured accuracy. The report
  checks the links with evidence the linker did not use (position, national-team shirt number) and writes
  a sample for manual review to `link_review_sample.csv`.

# 11. Connecting with database tools (optional)

| Tool | Connection |
|---|---|
| psql / DBeaver / pgAdmin | host `localhost`, port `5432`, database `scoutbase`; read-only user `scoutbase_analyst` (password from `PG_ANALYST_PASSWORD`) or `postgres` |
| mongosh / MongoDB Compass | `mongodb://root:rootpw@localhost:27017/?authSource=admin` (Docker) or `mongodb://localhost:27017` (no auth), database `scoutbase` |

# 12. Troubleshooting

| Problem | Fix |
|---|---|
| `connection refused` on port 5432 or 27017 | the database is not running: `docker compose ps`, or start the PostgreSQL/MongoDB service |
| `password authentication failed for user "postgres"` | put the correct password in `PG_ADMIN_DSN` in `.env` |
| MongoDB `Authentication failed` | Docker: use the URIs from `.env.example`; native without auth: set all three URIs to `mongodb://localhost:27017` |
| `extension "pg_trgm" is not available` | install the PostgreSQL contrib package (`postgresql-contrib` on Linux) |
| port 27017 already in use | set `MONGO_PORT=27018` in `.env` and use that port in the three `MONGO_*_URI` settings |
| port 5432 already in use | stop the other database, or change the left-hand port in `docker-compose.yml` and in `.env` |
| port 8000 in use | `python -m app --port 8080` |
| `ModuleNotFoundError` | activate the virtual environment, then `pip install -r requirements.txt` |
| MongoDB pages disagree with PostgreSQL after changing data by hand (e.g. in psql) | `python -m etl.sync --full` rebuilds MongoDB's copies without losing reports; `python -m etl.setup_all` restores a completely clean state |
| `/api/meta` shows `sync.failed` above 0 | `sync_outbox.last_error` says why (for example a wrong `MONGO_SYNC_URI`); fix it, then set `attempts = 0` on those rows |
| player photos do not appear | the photos load from Transfermarkt's image server; without internet access initials are shown instead |

# 13. Removing everything

```bash
docker compose down -v                  # removes the containers and their data
# native installs: DROP DATABASE scoutbase; in psql and db.dropDatabase() on 'scoutbase' in mongosh
```

# 14. Data sources and licences

- Transfermarkt data lake compiled by *salimt* (`github.com/salimt/football-datasets`); data from
  transfermarkt.com, used for non-commercial education.
- StatsBomb Open Data (`github.com/statsbomb/open-data`) — *data provided by StatsBomb (Hudl)*,
  used under the StatsBomb public data licence (non-commercial, attribution required).
