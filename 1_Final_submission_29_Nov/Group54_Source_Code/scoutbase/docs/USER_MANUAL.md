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
   Both databases are given the same 1 GB cache, which keeps the benchmark fair.

The default `.env.example` already matches these settings.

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
| `MONGO_URI` | `mongodb://scoutbase_app:scoutbase_app_pw@localhost:27017/scoutbase?authSource=scoutbase` | least-privilege user used by the web app (created by the setup) |
| `MONGO_DB` | `scoutbase` | database name |
| `JWT_SECRET` | *(change it)* | secret that signs login tokens; use 32+ random characters |
| `JWT_HOURS` | `12` | how long a login lasts |
| `DEMO_PASSWORD` | `Scoutbase2003!` | password of the demo accounts |

*Native PostgreSQL with a different password:* change the password inside `PG_ADMIN_DSN`.
*MongoDB without authentication:* `MONGO_ADMIN_URI=mongodb://localhost:27017` and
`MONGO_URI=mongodb://localhost:27017`.

# 5. Building the databases

With the databases running and the virtual environment active:

```bash
python -m etl.setup_all
```

This takes about 3–5 minutes and prints each step:

| Step | What happens |
|---|---|
| 4/8 Load PostgreSQL | creates the `scoutbase` database, the roles and 29 tables (one of them split into 6 partitions), loads ≈6 million rows with `COPY`, then adds foreign keys, indexes, views, materialised views, functions, triggers and row-level security |
| 5/8 Link players | matches StatsBomb players to Transfermarkt profiles (fuzzy name + nationality + club + age) |
| 6/8 Load MongoDB | creates validated collections, loads 823,553 events and 233 matches, builds indexes, runs the aggregation pipelines that derive per-match stats, style profiles and player documents, creates the app user |
| 7/8 Benchmark copy | loads the same events into PostgreSQL (`bench` schema) for the SQL-vs-NoSQL comparison |
| 8/8 Demo data | three example squads and a watchlist |

Steps 1–3 (download, clean, transform) are skipped because the cleaned data is included in
`data/processed/`. To rebuild everything from the original sources (≈1.2 GB download, internet needed):
`python -m etl.setup_all --fresh`.

The setup can be re-run at any time; it drops and rebuilds both databases.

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
MongoDB collection).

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
club — and the message explains why. Lines between players show chemistry (same club, league or
nationality). *Auto-fill XI* builds the best eleven that fits the budget; *Auto-fill U21* does the same
for young players. Changing the formation keeps your players and re-seats them.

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
your own. Each edit keeps the previous values in a revision history.

**Benchmark lab.** Run any benchmark workload live (sign-in required) and read the full results of the
last `python -m benchmarks.run`: latency, throughput, bulk load, single-row updates, index ablation,
storage and query plans.

**Admin** (admin only). Tabs: *Players* (create, edit and delete; see what a delete would cascade to;
try to delete a club to see the foreign key refuse it), *Record transfer* (one atomic database function
updates the player, club history, value and transfer list; plus adding a market valuation, which shows
the partition that stored it), *Audit log*, *Activity feed*, *Database stats*, *Query plans* and
*Maintenance* (refresh the analytics views).

# 8. Running the tests

```bash
python -m pytest -q
```

143 tests cover every API endpoint, the squad rules, row-level security, validation and injection
defences, database constraints and triggers, and that both engines return identical answers for the
benchmark queries. The databases must be built (section 5). Tests clean up after themselves.

# 9. Running the benchmark

```bash
python -m benchmarks.run --repeat 3     # about 7 minutes; or --quick for a 1-minute smoke test
```

Results go to `benchmarks/results/` (`latest.json` and five PNG charts) and appear on the Benchmark lab
page. For fair numbers, close other heavy programs, run on mains power, and keep the equal cache sizes
from `docker-compose.yml` (for native installs, set PostgreSQL `shared_buffers` to the size of the
MongoDB WiredTiger cache).

# 10. Connecting with database tools (optional)

| Tool | Connection |
|---|---|
| psql / DBeaver / pgAdmin | host `localhost`, port `5432`, database `scoutbase`; read-only user `scoutbase_analyst` (password from `PG_ANALYST_PASSWORD`) or `postgres` |
| mongosh / MongoDB Compass | `mongodb://root:rootpw@localhost:27017/?authSource=admin` (Docker) or `mongodb://localhost:27017` (no auth), database `scoutbase` |

# 11. Troubleshooting

| Problem | Fix |
|---|---|
| `connection refused` on port 5432 or 27017 | the database is not running: `docker compose ps`, or start the PostgreSQL/MongoDB service |
| `password authentication failed for user "postgres"` | put the correct password in `PG_ADMIN_DSN` in `.env` |
| MongoDB `Authentication failed` | Docker: use the URIs from `.env.example`; native without auth: set both URIs to `mongodb://localhost:27017` |
| `extension "pg_trgm" is not available` | install the PostgreSQL contrib package (`postgresql-contrib` on Linux) |
| port 5432 or 27017 already in use | stop the other database, or change the left-hand port in `docker-compose.yml` and in `.env` |
| port 8000 in use | `python -m app --port 8080` |
| `ModuleNotFoundError` | activate the virtual environment, then `pip install -r requirements.txt` |
| a page shows an error after changing data by hand | re-run `python -m etl.setup_all` to restore a clean state |
| player photos do not appear | the photos load from Transfermarkt's image server; without internet access initials are shown instead |

# 12. Removing everything

```bash
docker compose down -v                  # removes the containers and their data
# native installs: DROP DATABASE scoutbase; in psql and db.dropDatabase() on 'scoutbase' in mongosh
```

# 13. Data sources and licences

- Transfermarkt data lake compiled by *salimt* (`github.com/salimt/football-datasets`); data from
  transfermarkt.com, used for non-commercial education.
- StatsBomb Open Data (`github.com/statsbomb/open-data`) — *data provided by StatsBomb (Hudl)*,
  used under the StatsBomb public data licence (non-commercial, attribution required).
