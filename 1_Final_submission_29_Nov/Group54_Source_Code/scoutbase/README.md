# Scoutbase — a polyglot football scouting platform

**INF2003 Database Systems · Group 54** — Adil Hadi, Mohamad Danish, Mohamed Fazil, Mohamed Suhail, Mohammed Aamir

Scoutbase is a web app for football scouts and fantasy managers. It combines the **transfer market**
(92,671 players, 901,429 market valuations, 838,737 transfers, 1.9 million season statistics, 143,173 injuries)
with **event-level match data** (823,553 on-ball events: every pass, shot, carry, pressure and interception
from 233 matches). It uses two databases, each for the job it does best:

| | PostgreSQL 15+ (relational) | MongoDB 7/8 (document) |
|---|---|---|
| Holds | players, clubs, transfers, valuations, squads, users, audit log | match events, lineups, per-match stats, style profiles, scouting reports, activity feed |
| Why | strong integrity rules, joins, window functions, transactions, row-level security | nested, variable-shaped event data; flexible user documents; fast single-document reads |

Every page has an **"Under the hood"** drawer that shows the exact SQL / MongoDB queries the page just ran,
with timings. A built-in **Benchmark lab** runs the same question on both engines on identical data.

## Features

- **Squad builder** — pick a formation, sign players into slots on a pitch, stay inside a budget and a
  per-club limit (enforced by PostgreSQL triggers; the budget counts the price paid at signing, and a
  later transfer or position change that breaks a rule flags the squad instead of hiding it), see team
  chemistry, auto-fill the best XI with a PL/pgSQL algorithm, change formation without losing players
  (deferrable constraints), optimistic concurrency on every lineup change.
- **Player pages** — market-value history, transfers, career stats (ROLLUP), injuries, teammates, plus
  StatsBomb event data: shot maps with xG, pass maps, heatmaps, per-90 style radar and percentiles.
- **Transfer market** — spending by club and league, money flows between leagues (CUBE), age–value curve,
  momentum (regression slope of value), best and worst deals, agents, expiring contracts, dream XI.
- **Match centre and Zone lab** — shot maps, pass networks, heatmaps; draw a rectangle on the pitch
  and query every event inside it (MongoDB geospatial index).
- **Leaderboards, "Moneyball" similar-player finder** (cosine similarity in a MongoDB pipeline, priced
  with PostgreSQL market values) and **Six degrees of football** (recursive CTE shortest path through
  852,422 teammate links, cross-checked against MongoDB `$graphLookup`).
- **Scouting reports** — flexible MongoDB documents with full CRUD, full-text search, revision history
  kept by one atomic update pipeline (correct under concurrent edits), optional version check.
- **Admin** — create / update / delete players, record transfers atomically, audit log, EXPLAIN plans.
- **Consistency across the two databases** — a transactional outbox in PostgreSQL and a retrying worker
  keep MongoDB's derived copies (player documents, teammate graph, event-data links) in step; scouting
  reports about deleted players are kept; activity is never lost when MongoDB is briefly down;
  idempotency keys stop retried requests from creating duplicates.
- **Security** — bcrypt passwords checked inside PostgreSQL, JWT sessions, three roles, least-privilege
  database logins (the web app's MongoDB user cannot modify imported or derived data), row-level
  security, column privileges, NoSQL-injection filtering, strict `$jsonSchema` validators, and an
  activity feed that keeps private squads and reports private.

## Quick start

Prerequisites: **Python 3.10+** and either **Docker Desktop** or native **PostgreSQL 15+ and MongoDB 7+**.
Full instructions, configuration and troubleshooting: **[docs/USER_MANUAL.md](docs/USER_MANUAL.md)** (also as [PDF](docs/USER_MANUAL.pdf)).

```bash
# 1  databases (Docker) - or install PostgreSQL + MongoDB natively (see the manual)
docker compose up -d

# 2  Python environment
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt

# 3  configuration
cp .env.example .env                  # Windows: copy .env.example .env

# 4  build both databases from the bundled, cleaned data (about 3-5 minutes)
python -m etl.setup_all

# 5  run the app, then open http://localhost:8000
python -m app
```

Demo accounts (password `Scoutbase2003!`): `admin`, `manager`, `scout`.

## Tests and benchmarks

```bash
python -m pytest -q                      # 198 tests: API, business rules, concurrency, RLS, validators,
                                         #   sync + outage handling, cross-engine result equality
python -m benchmarks.run --repeat 3      # SQL-vs-NoSQL benchmark -> benchmarks/results/ (charts + latest.json)
python -m etl.sync --full                # rebuild MongoDB's copies of PostgreSQL data in place (keeps reports)
python -m etl.data_quality               # club-history reconciliation + player-link checks -> data/quality/
```

## Project layout

```
app/            FastAPI back end (routers/ = one module per page area; db.py = pools + query tracing;
                sync.py = PostgreSQL -> MongoDB outbox worker)
static/         front end: vanilla ES modules, Chart.js, SVG pitch graphics (no build step)
sql/            PostgreSQL schema, constraints, indexes, views, functions, triggers, security (run in order)
mongo/          MongoDB validators, index definitions and aggregation pipelines
etl/            download -> clean -> transform -> load pipeline, entity resolution, demo seed
benchmarks/     SQL-vs-NoSQL workloads, runner and charts
tests/          pytest suite
data/processed/ cleaned data loaded by the setup (data/raw is re-downloadable with --fresh)
docs/           user manual, diagrams
```

## Data sources and attribution

- **Transfermarkt data lake** (player profiles, market values, transfers, performances, injuries,
  national teams, teammates, clubs) — compiled by *salimt*, `github.com/salimt/football-datasets`.
  Data originates from transfermarkt.com; used here for non-commercial education.
- **StatsBomb Open Data** (FIFA World Cup 2022, UEFA Euro 2024, Copa América 2024, AFCON 2023,
  Bundesliga 2023/24) — `github.com/statsbomb/open-data`. *Data provided by StatsBomb (Hudl).*

Both sources are real-world data; the two were joined with a fuzzy entity-resolution step
(`etl/link_players.py`) that matched 82.5% of StatsBomb players to Transfermarkt profiles. The link
confidence is a heuristic score; `python -m etl.data_quality` checks the links against evidence the
linker did not use and exports a sample for manual review.
