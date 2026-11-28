"""One command to build everything.

    python -m etl.setup_all            # build databases from the processed data in data/processed
    python -m etl.setup_all --fresh    # re-download raw data and re-run cleaning/transforms first

Steps: [download] -> [clean Transfermarkt] -> [transform StatsBomb] -> load PostgreSQL
       -> link players (entity resolution) -> load MongoDB -> load bench copy
       -> train the AI fair-value model -> seed the demo recruitment story
"""
from __future__ import annotations

import argparse
import sys
import time

from app.config import ROOT
from etl import (clean_transfermarkt, download, link_players, load_bench, load_mongo, load_postgres, seed_demo,
                 transform_statsbomb)
from ml import train as ml_train

PROCESSED = ROOT / "data" / "processed"


def banner(text: str) -> None:
    print("\n" + "=" * 78 + f"\n {text}\n" + "=" * 78, flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fresh", action="store_true", help="download and re-process the raw data first")
    args = ap.parse_args(argv)
    t0 = time.time()
    need_tm = args.fresh or not (PROCESSED / "pg" / "players.csv.gz").exists()
    need_sb = args.fresh or not (PROCESSED / "mongo" / "events.jsonl.gz").exists()
    if need_tm or need_sb:
        banner("1/9  Download raw datasets")
        download.main(["--only", "tm"] if not need_sb else (["--only", "sb"] if not need_tm else []))
    if need_tm:
        banner("2/9  Clean Transfermarkt data")
        clean_transfermarkt.main()
    if need_sb:
        banner("3/9  Transform StatsBomb data")
        transform_statsbomb.main()
    banner("4/9  Load PostgreSQL")
    load_postgres.main(["--reset"])
    banner("5/9  Link StatsBomb <-> Transfermarkt players")
    link_players.main()
    banner("6/9  Load MongoDB")
    load_mongo.main(["--reset"])
    banner("7/9  Load relational copy of events (benchmark schema)")
    load_bench.main()
    banner("8/9  Train the AI fair-value model (cross-validated; predictions -> PostgreSQL, model card -> MongoDB)")
    ml_train.main([])
    banner("9/9  Seed the demo recruitment story (shortlist, transfer plan)")
    seed_demo.main()
    print(f"\nAll done in {(time.time() - t0) / 60:.1f} minutes.  Start the app with:  python -m app")
    return 0


if __name__ == "__main__":
    sys.exit(main())
