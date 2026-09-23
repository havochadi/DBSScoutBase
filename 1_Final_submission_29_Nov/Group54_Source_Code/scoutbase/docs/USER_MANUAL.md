---
title: "Scoutbase — User Manual"
subtitle: "INF2003 Database Systems · Group 54"
---

# 1. What is in the submission

| Folder / file | Contents |
|---|---|
| `app/` | FastAPI back end (Python). `routers/` has one module per area of the app. |
| `static/` | Front end: HTML, CSS and JavaScript modules (no build step needed). |
| `sql/` | PostgreSQL schema: types, tables, foreign keys, indexes, views, functions, triggers, security. |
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
| `MONGO_URI` | `mongodb://scoutbase_app:scoutbase_app_pw@localhost:27017/scoutbase?authSource=scoutbase` | the web app's user (role `scoutbase_web`, created by the setup): reads everything, writes only scouting reports, the activity feed and benchmark runs |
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

**Who can do what.** Row-level security in PostgreSQL enforces per-user rules (own squads, watchlists,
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
| 4/8 Load PostgreSQL | creates the `scoutbase` database, the roles and 31 tables (one of them split into 6 partitions), loads ≈6 million rows with `COPY`, reconciles club histories with the player profiles (section 10), then adds foreign keys, indexes, views, materialised views, functions, triggers and row-level security |
| 5/8 Link players | matches StatsBomb players to Transfermarkt profiles (fuzzy name + nationality + club + age) |
| 6/8 Load MongoDB | creates validated collections, loads 823,553 events and 233 matches, builds indexes, runs the aggregation pipelines that derive per-match stats, style profiles and player documents, creates the web and sync users |
| 7/8 Benchmark copy | loads the same events into PostgreSQL (`bench` schema) for the SQL-vs-NoSQL comparison |
| 8/8 Demo data | three example squads and a watchlist |

Steps 1–3 (download, clean, transform) are skipped because the cleaned data is included in
`data/processed/`. To rebuild everything from the original sources (≈1.2 GB download, internet needed):
`python -m etl.setup_all --fresh`.

The setup can be re-run at any time; it drops and rebuilds both databases - **including every squad and
scouting report users created**. To bring MongoDB's copies up to date without losing anything, use
`python -m etl.sync --full` instead (section 5.1).

## 5.1 Keeping MongoDB in step with PostgreSQL

MongoDB holds copies derived from PostgreSQL - `player_docs` (one document per player, used by the
benchmark) and `teammate_graph` (used by *Six degrees*) - and links from the event data to PostgreSQL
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

Everything can be browsed without logging in. Sign in (top right) to build squads, keep a watchlist,
write scouting reports and run live benchmarks. Demo accounts — password `Scoutbase2003!`:

| Username | Role | Can do |
|---|---|---|
| `admin` | admin | everything, plus the Admin page (create/edit/delete players, record transfers, audit log, query plans); sees every squad |
| `manager` | manager | own squads (two public demo squads), watchlist, scouting reports, live benchmarks |
| `scout` | scout | same as manager; owns the private "U21 Wonderkids" squad (invisible to others) |

New users can register from the sign-in dialog (they get the *scout* role).

# 7. Using Scoutbase

The left sidebar groups the pages. Every page has an **Under the hood** button (top bar): it lists
each database query the page ran — engine, statement, parameters, rows and time in milliseconds.
The **Theme** button switches between dark and light mode.

**Dashboard.** Headline numbers from both databases, a dream XI, the biggest deals of the season, the
fastest risers by market value, the expected-goals (xG) leaders and a live activity feed (a capped
MongoDB collection). The feed shows public activity to everyone; activity on private squads and
reports, and logins, is shown only to the user concerned (and to admins).

**Players.** Search with typos ("mbape", "bellingam"), filter by position, league, nationality, age,
value and foot, sort by rating, value or age. Tick players to compare them side by side.

**Player page.** Tabs: *Overview* (profile, market-value history, how the rating is built, momentum
and availability), *Career* (season-by-season statistics with totals), *Transfers*, *Injuries*,
*Teammates* (most productive partnerships), *Event data* (when the player appears in the StatsBomb
matches: shot map with xG, pass map, heatmap, per-90 radar and percentiles), *Similar players*
("Moneyball": same playing style, lower price) and *Scouting reports*. Add the player to your watchlist
from here.

**Clubs / club page.** Clubs by squad value; a club page shows the current squad, the transfer balance
by season, record signings and sales, and a **time machine**: pick any date to see who was at the club
on that day.

**Transfer market.** Fee volume by season, the biggest deals, club spending, where the money flows
between leagues, median market value by age, value momentum (rising and falling players), bargains and
overpays, best investments, super-agents and contracts expiring within 12 months.

**Squad builder.** Create a squad (name, formation, budget, maximum players per club, public or
private). Click a slot on the pitch to get suggestions that fit the position, or search for any player.
The database rejects signings that break a rule — wrong position, over budget, too many players from one
club — and the message explains why. The budget counts what each player cost **at signing**; later
changes to the player's market value do not affect it (the summary shows the squad's value today
separately). A transfer or a position change after signing can still make a player break the club limit
or no longer fit the slot: such changes are allowed, but the squad is then flagged with a warning that
lists the problem (fix it by releasing or replacing the player, or by raising the per-club limit).
Lines between players show chemistry (same club, league or
nationality). *Auto-fill XI* builds the best eleven that fits the budget; *Auto-fill U21* does the same
for young players. Changing the formation keeps your players and re-seats them. Every lineup change
raises the squad's version, so saving settings from an out-of-date page is refused with a request to
reload.

**Watchlist.** Players you follow, with priority, notes, current value, value trend per month since
you added them, contract and rating.

**Match centre.** Pick a tournament and a match to see the score, lineups, shot map with expected
goals (xG), pass network, heatmap and the full event list.

**Zone lab.** Drag a rectangle on the pitch and choose event types (shots, passes, carries …):
every matching event from all 233 matches is returned by a MongoDB geospatial query, with a
breakdown by event type and outcome and the most active players in that zone.

**Leaderboards.** Top players by xG, expected assists, progressive passes, pressures, interceptions
and more — totals or per 90 minutes, filtered by position group and competition.

**Six degrees.** Choose two players to see the shortest chain of teammates between them and the clubs
where each pair played together. *Engine duel* runs the same network question in both databases.

**Scouting reports.** Search reports (full-text), filter by verdict or tag, and create, edit or delete
your own. Each edit keeps the previous values in a revision history (the last 20). An edit and its
revision entry are one atomic update, so two people editing at once never lose a value from the history;
if the report changed since you opened it, saving is refused and you are asked to reload.

**Benchmark lab.** Run any benchmark workload live (sign-in required) and read the full results of the
last `python -m benchmarks.run`: latency, throughput, bulk load, single-row updates, index ablation,
storage and query plans.

**Admin** (admin only). Tabs: *Players* (create, edit and delete; see what a delete would cascade to;
try to delete a club to see the foreign key refuse it), *Record transfer* (one atomic database function
updates the player, club history, value and transfer list; plus adding a market valuation, which shows
the partition that stored it), *Audit log*, *Activity feed*, *Database stats*, *Query plans* and
*Maintenance* (refresh the analytics views). After a transfer or a player edit the message says how many
users' squads it pushed into a rule violation (they are flagged, not changed).

# 8. Running the tests

```bash
python -m pytest -q
```

198 tests cover every API endpoint, the squad rules (including players who change after signing and
concurrent signings), optimistic concurrency, row-level security, validation and injection defences,
the MongoDB validators and account privileges, report revisions under concurrent edits, the PostgreSQL →
MongoDB synchronisation and behaviour during a MongoDB outage, idempotent creation, the privacy of the
activity feed, and that both engines return identical results for every benchmark query. The databases
must be built (section 5). Tests clean up after themselves (about 20 seconds).

# 9. Running the benchmark

```bash
python -m benchmarks.run --repeat 3     # about 10 minutes; or --quick for a 1-minute smoke test
```

Results go to `benchmarks/results/` (`latest.json` and five PNG charts) and appear on the Benchmark lab
page. `latest.json` records the machine, the exact server versions and settings, the client drivers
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
