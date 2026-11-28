# Scoutbase — recruitment intelligence for football managers

**INF2003 Database Systems · Group 54** — Adil Hadi, Mohamad Danish, Mohamed Fazil, Mohamed Suhail, Mohammed Aamir

A football manager's most expensive decisions are about **who to buy**. Scoutbase supports that decision
from start to finish:

1. **Audit the squad** — every player under contract, with age, contract, last season's minutes, fitness and
   value, and a **needs analysis** that compares each position with a top-quarter side in the club's own league.
2. **Find targets** — every player who fits the need and the budget, ranked on six explainable components
   (quality, upgrade over the current option, value for money, age, fitness, contract leverage) that the manager
   weights, optionally re-ranked by **playing style** ("plays like…", from match event data).
3. **Check the price** — an **AI fair-value model** (gradient-boosted trees, cross-validated, with a calibrated
   80% range) estimates what each player should cost from his profile and output, without seeing his price, and
   explains what drives the estimate compared with his league peers.
4. **Run the pipeline** — the club's shared shortlist moves targets from *identified* to *signed* through a state
   machine the database enforces (scouts build the list; only a manager opens negotiations, and only with a maximum
   fee), with an append-only history and the scouts' reports alongside.
5. **Plan the window** — next season's squad in a formation, with a transfer budget in which **sales pay for
   signings**, and a before/after view of whether the plan fixes the weak spots.

It is built on real data: the **transfer market** (92,671 players, 901,429 market valuations, 838,737 transfers,
1.9 million season statistics, 143,173 injuries) and **event-level match data** (823,553 on-ball events from 233
matches). Two databases, each for the job it does best:

| | PostgreSQL 15+ (relational) | MongoDB 7/8 (document) |
|---|---|---|
| Holds | players, clubs, transfers, valuations, the shortlist pipeline, transfer plans, AI predictions, users, audit log | match events, lineups, per-match stats, playing-style profiles, scouting reports, the AI model registry, activity feed |
| Why | integrity rules as triggers and constraints, joins, window functions, transactions, club-scoped row-level security | nested, variable-shaped event data; flexible, evolving documents; geospatial and text indexes; in-database similarity |

The interface is deliberately small – six tabs: **Office · Squad audit · Find targets · Shortlist · Plans ·
Reports**, plus player pages and **SQL vs NoSQL** (the benchmark, with live runs of any question on both engines).
Every page has an **"Under the hood"** drawer showing the exact SQL / MongoDB queries it ran, with timings, and a
**DB details** switch that labels each panel with its engine and query.

## What is in the databases

- **Recruitment rules in PostgreSQL** — `09_recruitment.sql`: the pipeline state machine (`pipeline_transitions`
  + a trigger that also checks the role allowed to make each move), an append-only history written only by a
  `SECURITY DEFINER` trigger, transfer-plan triggers (positional fit, budget net of sales, a sale cannot be
  cancelled if the signings need its money, departures must be the club's players), row locks against concurrent
  overspending, deferrable composite foreign keys for formation changes, optimistic concurrency, and the analysis
  functions `club_squad()`, `club_needs()` (league benchmark with window functions and `percentile_disc`) and
  `recruitment_targets()`.
- **Club-scoped security** — every person works for a club; row-level security shares the shortlist and plans
  with the club's *verified* staff only, a self-declared club grants nothing until an admin verifies it, and only
  managers may hold transfer plans. Scouting reports and activity are club-internal in MongoDB as well.
- **AI fair value** — features engineered in one SQL view (`v_player_features`, leave-one-out club and league
  levels so a player's own price never leaks in), a scikit-learn model trained with 5-fold cross-validation
  (R² 0.88 on the log scale against 0.78 for ridge regression and 0.05 for a position-and-age baseline),
  conformal calibration so the 80% range really covers 80% of unseen players, out-of-fold predictions stored in
  PostgreSQL, and the model card in MongoDB. The sync worker re-scores a player an admin changes.
- **Evidence on the player page** — event data from MongoDB (shot map, heatmap, passing network and per-90 radar from aggregation
  pipelines), *cheaper alternatives* by playing style (cosine similarity computed inside MongoDB, priced from
  PostgreSQL), and *who in your squad can vouch for him* (a recursive CTE over 852,422 teammate links, cross-checked against MongoDB's `$graphLookup`).
- **Consistency across the two databases** — a transactional outbox and a retrying worker keep MongoDB's derived
  copies in step; nothing is lost when MongoDB is briefly down; idempotency keys stop duplicates.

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

# 4  build both databases from the bundled, cleaned data, train the AI model, seed the demo (about 3-5 minutes)
python -m etl.setup_all

# 5  run the app, then open http://localhost:8000
python -m app
```

Demo accounts (password `Scoutbase2003!`): `manager` and `scout` (Newcastle United), `rival` (Aston Villa),
`admin`. On the home page, **"Try it as Newcastle United's manager"** signs in with one click.

## Tests and benchmarks

```bash
python -m pytest -q                      # 207 tests: API, plan and pipeline rules, role rules, concurrency,
                                         #   club-scoped RLS, AI leakage/accuracy/calibration, validators,
                                         #   sync + outage handling, cross-engine result equality
python -m ml.train                       # retrain the AI model (about 1 minute)
python -m benchmarks.run --repeat 3      # SQL-vs-NoSQL benchmark (performance analysis) -> benchmarks/results/
python -m etl.sync --full                # rebuild MongoDB's copies of PostgreSQL data in place
python -m etl.data_quality               # club-history reconciliation + player-link checks -> data/quality/
```

## Project layout

```
app/            FastAPI back end (routers/ = one module per area: recruitment, plans, ai, players, ...;
                db.py = pools + query tracing; sync.py = PostgreSQL -> MongoDB outbox worker)
ml/             AI fair-value model: features, training + evaluation, scoring and explanations
static/         front end: vanilla ES modules, Chart.js, SVG pitch graphics (no build step)
sql/            PostgreSQL schema, constraints, indexes, views, functions, triggers, AI and recruitment
                layers, security (run in order 01 -> 11)
mongo/          MongoDB validators, index definitions and aggregation pipelines
etl/            download -> clean -> transform -> load pipeline, entity resolution, demo seed
benchmarks/     SQL-vs-NoSQL workloads, runner and charts
tests/          pytest suite
data/processed/ cleaned data loaded by the setup (data/raw is re-downloadable with --fresh)
docs/           user manual, diagrams, screenshots
```

## Data sources and attribution

- **Transfermarkt data lake** (player profiles, market values, transfers, performances, injuries,
  national teams, teammates, clubs) — compiled by *salimt*, `github.com/salimt/football-datasets`.
  Data originates from transfermarkt.com; used here for non-commercial education.
- **StatsBomb Open Data** (FIFA World Cup 2022, UEFA Euro 2024, Copa América 2024, AFCON 2023,
  Bundesliga 2023/24) — `github.com/statsbomb/open-data`. *Data provided by StatsBomb (Hudl).*

Both sources are real-world data; the two were joined with a fuzzy entity-resolution step
(`etl/link_players.py`) that matched 82.5% of StatsBomb players to Transfermarkt profiles. Club names in the
demo (Newcastle United, Aston Villa) are used only to illustrate the workflow on public data; the demo accounts
and their shortlists and plans are fictional.
