"""Download the raw datasets used by Scoutbase.

Sources
-------
1. Transfermarkt football datalake  (salimt/football-datasets, GitHub, CSV)
   player profiles, market values, transfers, season performances, injuries,
   national-team careers, teammate links, clubs, club seasons, club hierarchy.
2. StatsBomb Open Data (statsbomb/open-data, GitHub, JSON)
   competitions, matches, lineups and full event streams for selected
   tournaments.  Attribution: "Data provided by StatsBomb (Hudl)".

Usage
-----
    python -m etl.download              # everything (~1.2 GB raw)
    python -m etl.download --lite       # World Cup 2022 only for StatsBomb
    python -m etl.download --only tm    # just the Transfermarkt CSVs

The script is idempotent: files that already exist are skipped.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"

TM_RAW = "https://raw.githubusercontent.com/salimt/football-datasets/main/datalake/transfermarkt"
TM_LFS = "https://media.githubusercontent.com/media/salimt/football-datasets/main/datalake/transfermarkt"
TM_FILES = {
    # file name                              : served through Git LFS?
    "player_profiles/player_profiles.csv": False,
    "player_market_value/player_market_value.csv": False,
    "player_latest_market_value/player_latest_market_value.csv": False,
    "player_injuries/player_injuries.csv": False,
    "player_national_performances/player_national_performances.csv": False,
    "player_teammates_played_with/player_teammates_played_with.csv": False,
    "team_details/team_details.csv": False,
    "team_competitions_seasons/team_competitions_seasons.csv": False,
    "team_children/team_children.csv": False,
    "player_performances/player_performances.csv": True,
    "transfer_history/transfer_history.csv": True,
}

SB_BASE = "https://raw.githubusercontent.com/statsbomb/open-data/master/data"
# (competition_id, season_id, label)
SB_COMPETITIONS = [
    (43, 106, "FIFA World Cup 2022"),
    (55, 282, "UEFA Euro 2024"),
    (223, 282, "Copa America 2024"),
    (1267, 107, "Africa Cup of Nations 2023"),
    (9, 281, "Bundesliga 2023/24"),
]
SB_LITE = [(43, 106, "FIFA World Cup 2022")]


def fetch(url: str, dest: Path, retries: int = 4) -> str:
    if dest.exists() and dest.stat().st_size > 0:
        return "skip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "scoutbase-etl/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            tmp.replace(dest)
            return "ok"
        except Exception as exc:  # network hiccups: back off and retry
            if attempt == retries:
                raise RuntimeError(f"failed {url}: {exc}") from exc
            time.sleep(2 * attempt)
    return "fail"


def download_transfermarkt() -> None:
    out = RAW / "transfermarkt"
    print(f"[tm] downloading {len(TM_FILES)} Transfermarkt CSV files -> {out}")
    for rel, lfs in TM_FILES.items():
        url = f"{TM_LFS if lfs else TM_RAW}/{rel}"
        status = fetch(url, out / Path(rel).name)
        print(f"   {status:4s} {Path(rel).name}")


def download_statsbomb(competitions, workers: int = 8) -> None:
    out = RAW / "statsbomb"
    fetch(f"{SB_BASE}/competitions.json", out / "competitions.json")
    match_ids: list[int] = []
    for comp_id, season_id, label in competitions:
        dest = out / "matches" / str(comp_id) / f"{season_id}.json"
        fetch(f"{SB_BASE}/matches/{comp_id}/{season_id}.json", dest)
        ids = [m["match_id"] for m in json.loads(dest.read_text(encoding="utf-8"))]
        print(f"[sb] {label}: {len(ids)} matches")
        match_ids.extend(ids)

    jobs = []
    for mid in match_ids:
        jobs.append((f"{SB_BASE}/events/{mid}.json", out / "events" / f"{mid}.json"))
        jobs.append((f"{SB_BASE}/lineups/{mid}.json", out / "lineups" / f"{mid}.json"))
    print(f"[sb] fetching {len(jobs)} event/lineup files with {workers} workers ...")
    done = 0
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(fetch, u, d) for u, d in jobs]
        for fut in cf.as_completed(futures):
            fut.result()
            done += 1
            if done % 50 == 0 or done == len(jobs):
                print(f"   {done}/{len(jobs)}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lite", action="store_true", help="StatsBomb: World Cup 2022 only")
    ap.add_argument("--only", choices=["tm", "sb"], help="download only one source")
    args = ap.parse_args(argv)
    if args.only in (None, "tm"):
        download_transfermarkt()
    if args.only in (None, "sb"):
        download_statsbomb(SB_LITE if args.lite else SB_COMPETITIONS)
    print("done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
