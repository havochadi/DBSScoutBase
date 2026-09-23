"""Clean the raw Transfermarkt datalake into relational, FK-consistent CSV files.

Input : data/raw/transfermarkt/*.csv            (salimt/football-datasets)
Output: data/processed/pg/<table>.csv.gz        (ready for PostgreSQL COPY)
        data/processed/pg/_quality_report.json  (what was fixed/dropped and why)

Every rule below corresponds to a constraint in sql/02_tables.sql, so the load
never fails half-way: rows that would violate a PK/FK/CHECK are either repaired
(e.g. height 0 -> NULL) or dropped, and the counts are written to the quality
report (used in the final report's data-cleaning section).

Run:  python -m etl.clean_transfermarkt
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "transfermarkt"
OUT = ROOT / "data" / "processed" / "pg"

PSEUDO_CLUB_NAMES = {"Retired", "Without Club", "Unknown", "---", "Career break"}
CONTINENTAL = {  # club competitions that are not domestic leagues/cups
    "CL", "CLQ", "EL", "ELQ", "UEFA", "UCOL", "ECLQ", "USC", "KLUB", "CLI", "CS", "SUCL",
    "RECO", "ACL", "ACLQ", "AFCL", "CAFC", "CCL", "CCLQ", "CONC", "UI", "UEQ", "ACL2",
    "ACLE", "AFCC", "CGB2", "FIWC",
}
QUALITY: dict[str, dict] = {}


def log_quality(table: str, **counts) -> None:
    QUALITY.setdefault(table, {}).update({k: int(v) for k, v in counts.items()})


def read(name: str, **kw) -> pd.DataFrame:
    return pd.read_csv(RAW / name, low_memory=False, **kw)


def season_start(s: pd.Series) -> pd.Series:
    """'15/16' -> 2015, '99/00' -> 1999, '1900/01' -> 1900, '2023' -> 2023."""
    s = s.astype("string").str.strip()
    first = pd.to_numeric(s.str.split("/").str[0], errors="coerce").astype("float64")
    out = first.copy()
    two = (first < 100).fillna(False)
    out[two] = np.where(first[two] > 30, 1900 + first[two], 2000 + first[two])
    return out.round().astype("Int64")


def to_date(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce", format="mixed").dt.date


def strip_id_suffix(s: pd.Series) -> pd.Series:
    """'Miroslav Klose (10)' -> 'Miroslav Klose'."""
    return s.astype("string").str.replace(r"\s*\(\d+\)\s*$", "", regex=True).str.strip()


def write(df: pd.DataFrame, table: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{table}.csv.gz"
    df.to_csv(path, index=False, compression={"method": "gzip", "compresslevel": 6})
    print(f"   wrote {table:26s} {len(df):>10,} rows")


# ----------------------------------------------------------------------------
def main() -> int:
    t0 = time.time()
    print("[clean] reading raw Transfermarkt files ...")
    prof = read("player_profiles.csv")
    teams = read("team_details.csv")
    cseas = read("team_competitions_seasons.csv")
    child = read("team_children.csv")
    perf = read("player_performances.csv")
    trans = read("transfer_history.csv")
    mv = read("player_market_value.csv")
    mv_latest = read("player_latest_market_value.csv")
    inj = read("player_injuries.csv")
    nat = read("player_national_performances.csv")
    mates = read("player_teammates_played_with.csv")

    # ---------------------------------------------------------------- countries
    def split_cit(x):
        if pd.isna(x):
            return []
        return [c.strip() for c in re.split(r"\s{2,}", str(x).strip()) if c.strip()]

    prof["cit_list"] = prof["citizenship"].map(split_cit)
    names = set()
    for lst in prof["cit_list"]:
        names.update(lst)
    names.update(prof["country_of_birth"].dropna().astype(str).str.strip())
    names.update(teams["country_name"].dropna().astype(str).str.strip())
    names.discard("")
    countries = pd.DataFrame({"name": sorted(names)})
    countries.insert(0, "country_id", np.arange(1, len(countries) + 1))
    cid = dict(zip(countries["name"], countries["country_id"]))
    # StatsBomb spells some countries differently; store the alias for linking
    sb_alias = {
        "Tanzania": "Tanzania, United Republic of", "Cote d'Ivoire": "Côte d'Ivoire",
        "United States": "United States of America", "Iran": "Iran, Islamic Republic of",
        "Bosnia-Herzegovina": "Bosnia and Herzegovina", "Türkiye": "Turkey",
        "Korea, South": "Korea (South)", "Venezuela": "Venezuela (Bolivarian Republic)",
        "DR Congo": "Congo, (Kinshasa)", "The Gambia": "Gambia", "North Macedonia": "Macedonia, Republic of",
    }
    countries["sb_name"] = countries["name"].map(lambda n: sb_alias.get(n, n))
    log_quality("countries", rows=len(countries))

    # ------------------------------------------------------------- competitions
    comp_names = (perf.groupby(["competition_id", "competition_name"]).size().reset_index(name="n")
                  .sort_values("n", ascending=False).drop_duplicates("competition_id"))
    comps = comp_names[["competition_id", "competition_name"]].rename(columns={"competition_name": "name"})
    league_info = (cseas.groupby("competition_id")
                   .agg(league_name=("competition_name", "first"),
                        tier=("season_league_level_level_number", "min")).reset_index())
    comps = comps.merge(league_info, on="competition_id", how="outer")
    comps["name"] = comps["name"].fillna(comps["league_name"])
    comps["kind"] = np.where(comps["tier"].notna(), "league",
                             np.where(comps["competition_id"].isin(CONTINENTAL), "continental", "cup"))
    # country of a league = most common country of clubs that played in it
    teams["club_name_clean"] = strip_id_suffix(teams["club_name"])
    club_country = teams.drop_duplicates("club_id").set_index("club_id")["country_name"]
    cs_c = cseas[["competition_id", "club_id"]].drop_duplicates()
    cs_c["country"] = cs_c["club_id"].map(club_country)
    comp_country = (cs_c.dropna().groupby("competition_id")["country"]
                    .agg(lambda s: s.value_counts().index[0]))
    comps["country_id"] = comps["competition_id"].map(comp_country).map(cid).astype("Int64")
    comps["tier"] = comps["tier"].astype("Int64")
    comps = comps[["competition_id", "name", "kind", "country_id", "tier"]].drop_duplicates("competition_id")
    comps = comps[comps["competition_id"].notna() & comps["name"].notna()]
    log_quality("competitions", rows=len(comps))

    # ------------------------------------------------------------------- clubs
    ids = set(teams["club_id"]) | set(trans["from_team_id"]) | set(trans["to_team_id"]) \
        | set(perf["team_id"]) | set(prof["current_club_id"]) | set(cseas["club_id"]) \
        | set(child["parent_team_id"]) | set(child["child_team_id"]) \
        | set(prof["on_loan_from_club_id"].dropna().astype(int))
    clubs = pd.DataFrame({"club_id": sorted(int(i) for i in ids if pd.notna(i))})

    def best_name(df, id_col, name_col):
        g = df[[id_col, name_col]].dropna()
        g = g.groupby([id_col, name_col]).size().reset_index(name="n").sort_values("n", ascending=False)
        return g.drop_duplicates(id_col).set_index(id_col)[name_col]

    n_details = teams.drop_duplicates("club_id").set_index("club_id")["club_name_clean"]
    n_seasons = best_name(cseas, "club_id", "team_name")
    n_perf = best_name(perf, "team_id", "team_name")
    n_prof = best_name(prof, "current_club_id", "current_club_name")
    t_from = trans[["from_team_id", "from_team_name"]].rename(columns={"from_team_id": "id", "from_team_name": "nm"})
    t_to = trans[["to_team_id", "to_team_name"]].rename(columns={"to_team_id": "id", "to_team_name": "nm"})
    n_trans = best_name(pd.concat([t_from, t_to]), "id", "nm")
    n_child = best_name(pd.concat([
        child[["parent_team_id", "parent_team_name"]].rename(columns={"parent_team_id": "id", "parent_team_name": "nm"}),
        child[["child_team_id", "child_team_name"]].rename(columns={"child_team_id": "id", "child_team_name": "nm"})]), "id", "nm")
    name = clubs["club_id"].map(n_details)
    for alt in (n_seasons, n_perf, n_prof, n_child, n_trans):
        name = name.fillna(clubs["club_id"].map(alt))
    clubs["name"] = name.fillna("Club #" + clubs["club_id"].astype(str))
    clubs["short_name"] = clubs["club_id"].map(n_trans)
    clubs["slug"] = clubs["club_id"].map(teams.drop_duplicates("club_id").set_index("club_id")["club_slug"])
    clubs["logo_url"] = clubs["club_id"].map(teams.drop_duplicates("club_id").set_index("club_id")["logo_url"])
    # country: team_details, else country of the league the club most recently played in
    latest_league = (cseas.sort_values("season_id").drop_duplicates("club_id", keep="last")
                     .set_index("club_id")["competition_id"])
    perf_league = perf[perf["competition_id"].isin(set(comps.loc[comps["kind"] == "league", "competition_id"]))]
    perf_latest_league = (perf_league.assign(ss=season_start(perf_league["season_name"]))
                          .sort_values("ss").drop_duplicates("team_id", keep="last")
                          .set_index("team_id")["competition_id"])
    clubs["league_id"] = clubs["club_id"].map(latest_league)
    clubs["league_id"] = clubs["league_id"].fillna(clubs["club_id"].map(perf_latest_league))
    comp_cty = comps.set_index("competition_id")["country_id"]
    country = clubs["club_id"].map(club_country).map(cid).astype("Int64")
    country = country.fillna(clubs["league_id"].map(comp_cty).astype("Int64"))
    clubs["country_id"] = country.astype("Int64")
    clubs["is_pseudo"] = clubs["name"].isin(PSEUDO_CLUB_NAMES)
    clubs = clubs[["club_id", "name", "short_name", "slug", "country_id", "league_id", "logo_url", "is_pseudo"]]
    club_ids = set(clubs["club_id"])
    log_quality("clubs", rows=len(clubs), from_team_details=len(n_details),
                derived_from_other_files=len(clubs) - len(n_details))

    # -------------------------------------------------------- club affiliations
    aff = child[["parent_team_id", "child_team_id"]].rename(
        columns={"parent_team_id": "parent_club_id", "child_team_id": "child_club_id"})
    n0 = len(aff)
    aff = aff[aff["parent_club_id"] != aff["child_club_id"]].drop_duplicates()
    log_quality("club_affiliations", raw=n0, dropped_self_links=n0 - len(aff), rows=len(aff))

    # ------------------------------------------------------------------ agents
    agents = (prof[["player_agent_id", "player_agent_name"]].dropna()
              .rename(columns={"player_agent_id": "agent_id", "player_agent_name": "name"}))
    agents["agent_id"] = agents["agent_id"].astype(int)
    agents = agents.drop_duplicates("agent_id")
    log_quality("agents", rows=len(agents))

    # ----------------------------------------------------------------- players
    p = pd.DataFrame({"player_id": prof["player_id"].astype(int)})
    p["name"] = strip_id_suffix(prof["player_name"])
    p["full_name"] = prof["name_in_home_country"]
    # a few profiles only carry the id in the name field -> rebuild it from the URL slug
    missing_name = p["name"].isna() | (p["name"].fillna("").str.len() == 0)
    from_slug = prof["player_slug"].astype("string").str.replace("-", " ").str.title()
    p.loc[missing_name, "name"] = from_slug[missing_name].fillna(prof["name_in_home_country"][missing_name])
    log_quality("players", name_rebuilt_from_slug=missing_name.sum())
    p["slug"] = prof["player_slug"]
    p["date_of_birth"] = to_date(prof["date_of_birth"])
    p["place_of_birth"] = prof["place_of_birth"]
    p["birth_country_id"] = prof["country_of_birth"].map(cid).astype("Int64")
    h = pd.to_numeric(prof["height"], errors="coerce")
    bad_h = ~h.between(140, 215) & h.notna()
    p["height_cm"] = h.where(~bad_h).astype("Int64")
    p["foot"] = prof["foot"].where(prof["foot"].isin(["left", "right", "both"]))
    grp_map = {"Goalkeeper": "Goalkeeper", "Defender": "Defender", "Midfield": "Midfield", "Attack": "Attack"}
    p["position_group"] = prof["main_position"].map(grp_map)
    pos = prof["position"].astype("string")
    p["position"] = pos.str.split(" - ").str[-1].str.strip()
    p["current_club_id"] = prof["current_club_id"].astype("Int64")
    p["on_loan_from_club_id"] = prof["on_loan_from_club_id"].astype("Int64")
    p["joined_on"] = to_date(prof["joined"])
    ce = pd.to_datetime(prof["contract_expires"], errors="coerce", format="mixed")
    jo = pd.to_datetime(prof["joined"], errors="coerce", format="mixed")
    bad_contract = (ce < jo).fillna(False)
    p["contract_expires"] = ce.where(~bad_contract).dt.date
    p["agent_id"] = prof["player_agent_id"].astype("Int64")
    p["outfitter"] = prof["outfitter"]
    p["image_url"] = prof["player_image_url"]
    p["is_eu"] = prof["is_eu"]
    p["date_of_death"] = to_date(prof["date_of_death"])
    dob = pd.to_datetime(p["date_of_birth"])
    bad_dob = ~dob.between("1900-01-01", "2015-12-31") & dob.notna()
    p.loc[bad_dob, "date_of_birth"] = None
    p = p.drop_duplicates("player_id")
    player_ids = set(p["player_id"])
    log_quality("players", rows=len(p), height_zero_or_implausible_set_null=bad_h.sum(),
                contract_before_join_set_null=bad_contract.sum(),
                implausible_dob_set_null=bad_dob.sum(), missing_dob=p["date_of_birth"].isna().sum())

    # ----------------------------------------------------- player citizenships
    rows = []
    for pid, lst in zip(prof["player_id"], prof["cit_list"]):
        seen = set()
        for i, c in enumerate(lst):
            if c in cid and c not in seen:
                rows.append((int(pid), cid[c], i == 0))
                seen.add(c)
    cit = pd.DataFrame(rows, columns=["player_id", "country_id", "is_primary"])
    log_quality("player_citizenships", rows=len(cit), dual_nationals=int((cit.groupby("player_id").size() > 1).sum()))

    # -------------------------------------------------------- market valuations
    v = pd.concat([mv, mv_latest], ignore_index=True)
    v = v.rename(columns={"date_unix": "valuation_date", "value": "value_eur"})
    v["valuation_date"] = pd.to_datetime(v["valuation_date"], errors="coerce")
    v["value_eur"] = pd.to_numeric(v["value_eur"], errors="coerce")
    n0 = len(v)
    v = v.dropna(subset=["valuation_date", "value_eur"])
    v = v[(v["value_eur"] >= 0) & v["player_id"].isin(player_ids)]
    v = v.sort_values(["player_id", "valuation_date"]).drop_duplicates(["player_id", "valuation_date"], keep="last")
    v["value_eur"] = v["value_eur"].astype("int64")
    v["valuation_date"] = v["valuation_date"].dt.date
    log_quality("market_valuations", raw_rows=n0, rows=len(v), duplicates_or_invalid_dropped=n0 - len(v))

    # current / peak value (denormalised onto players; kept in sync by trigger afterwards)
    last = v.drop_duplicates("player_id", keep="last").set_index("player_id")
    p["market_value_eur"] = p["player_id"].map(last["value_eur"]).astype("Int64")
    p["market_value_date"] = p["player_id"].map(last["valuation_date"])
    p["peak_value_eur"] = p["player_id"].map(v.groupby("player_id")["value_eur"].max()).astype("Int64")
    # the player's "current club" must exist in clubs
    for col in ("current_club_id", "on_loan_from_club_id"):
        p.loc[~p[col].isin(club_ids), col] = pd.NA
    p.loc[p["agent_id"].notna() & ~p["agent_id"].isin(set(agents["agent_id"])), "agent_id"] = pd.NA

    # --------------------------------------------------------------- transfers
    t = trans.copy()
    n0 = len(t)
    t["transfer_date"] = pd.to_datetime(t["transfer_date"], errors="coerce")
    stats = {"raw": n0}
    m_player = t["player_id"].isin(player_ids)
    stats["dropped_unknown_player"] = (~m_player).sum()
    t = t[m_player]
    m_date = t["transfer_date"].between("1950-01-01", "2030-12-31")
    stats["dropped_bad_date"] = (~m_date).sum()
    t = t[m_date]
    m_same = t["from_team_id"] != t["to_team_id"]
    stats["dropped_same_club"] = (~m_same).sum()
    t = t[m_same]
    before = len(t)
    t = t.drop_duplicates(["player_id", "transfer_date", "from_team_id", "to_team_id"])
    stats["dropped_duplicates"] = before - len(t)
    t = pd.DataFrame({
        "player_id": t["player_id"].astype(int),
        "season_start": season_start(t["season_name"]),
        "transfer_date": t["transfer_date"].dt.date,
        "from_club_id": t["from_team_id"].astype(int),
        "to_club_id": t["to_team_id"].astype(int),
        "kind": t["transfer_type"].where(t["transfer_type"].isin(["Transfer", "Loan", "Return from loan", "Draft"]), "Transfer"),
        "fee_eur": pd.to_numeric(t["transfer_fee"], errors="coerce").clip(lower=0).astype("Int64"),
        "market_value_eur": pd.to_numeric(t["value_at_transfer"], errors="coerce").clip(lower=0).astype("Int64"),
    })
    t["season_start"] = t["season_start"].fillna(pd.to_datetime(t["transfer_date"]).dt.year.astype("Int64"))
    t = t.sort_values(["transfer_date", "player_id"])
    stats["rows"] = len(t)
    log_quality("transfers", **stats)

    # ----------------------------------------------------- player season stats
    s = perf.copy()
    n0 = len(s)
    s = s[s["player_id"].isin(player_ids) & s["team_id"].isin(club_ids) & s["competition_id"].isin(set(comps["competition_id"]))]
    ints = ["nb_in_group", "nb_on_pitch", "goals", "assists", "own_goals", "subed_in", "subed_out", "yellow_cards",
            "second_yellow_cards", "direct_red_cards", "penalty_goals", "goals_conceded", "clean_sheets"]
    for c in ints:
        s[c] = pd.to_numeric(s[c], errors="coerce").fillna(0).clip(lower=0).astype(int)
    stats_df = pd.DataFrame({
        "player_id": s["player_id"].astype(int),
        "season_start": season_start(s["season_name"]),
        "competition_id": s["competition_id"],
        "club_id": s["team_id"].astype(int),
        "squad_apps": s["nb_in_group"], "apps": s["nb_on_pitch"], "goals": s["goals"], "assists": s["assists"],
        "own_goals": s["own_goals"], "subbed_on": s["subed_in"], "subbed_off": s["subed_out"],
        "yellow_cards": s["yellow_cards"], "second_yellows": s["second_yellow_cards"], "red_cards": s["direct_red_cards"],
        "penalty_goals": s["penalty_goals"],
        "minutes": pd.to_numeric(s["minutes_played"], errors="coerce").astype("Int64"),
        "goals_conceded": s["goals_conceded"], "clean_sheets": s["clean_sheets"],
    })
    stats_df = stats_df.dropna(subset=["season_start"])
    stats_df = stats_df.drop_duplicates(["player_id", "season_start", "competition_id", "club_id"])
    stats_df.loc[stats_df["apps"] > stats_df["squad_apps"], "squad_apps"] = stats_df["apps"]
    log_quality("player_season_stats", raw=n0, rows=len(stats_df), minutes_missing=stats_df["minutes"].isna().sum())

    # ---------------------------------------------------------------- injuries
    i = inj.copy()
    n0 = len(i)
    i["from_date"] = pd.to_datetime(i["from_date"], errors="coerce")
    i["end_date"] = pd.to_datetime(i["end_date"], errors="coerce")
    i = i[i["player_id"].isin(player_ids) & i["from_date"].notna()]
    i.loc[i["end_date"] < i["from_date"], "end_date"] = pd.NaT
    injuries = pd.DataFrame({
        "player_id": i["player_id"].astype(int),
        "season_start": season_start(i["season_name"]),
        "injury": i["injury_reason"].fillna("Unknown injury").astype(str).str.strip(),
        "from_date": i["from_date"].dt.date,
        "end_date": i["end_date"].dt.date,
        "days_missed": pd.to_numeric(i["days_missed"], errors="coerce").clip(lower=0).astype("Int64"),
        "games_missed": pd.to_numeric(i["games_missed"], errors="coerce").clip(lower=0).astype("Int64"),
    })
    log_quality("injuries", raw=n0, rows=len(injuries), ongoing_or_unknown_end=injuries["end_date"].isna().sum())

    # ------------------------------------------ national teams (inferred names)
    n = nat[nat["player_id"].isin(player_ids)].copy()
    prim = cit[cit["is_primary"]].set_index("player_id")["country_id"]
    anyc = cit.groupby("player_id")["country_id"].apply(set)
    n["primary_country"] = n["player_id"].map(prim)
    team_country = (n.dropna(subset=["primary_country"]).groupby("team_id")["primary_country"]
                    .agg(lambda s: s.value_counts().index[0]))
    team_share = (n.dropna(subset=["primary_country"]).groupby("team_id")
                  .apply(lambda g: (g["primary_country"] == g["primary_country"].value_counts().index[0]).mean(),
                         include_groups=False))
    team_stats = n.groupby("team_id").agg(max_caps=("matches", "max"), players=("player_id", "nunique"),
                                          total_caps=("matches", "sum"))
    nt = team_stats.join(team_country.rename("country_id")).join(team_share.rename("share")).reset_index()
    nt = nt.dropna(subset=["country_id"])
    nt["country_id"] = nt["country_id"].astype(int)
    # the senior team of a country is the one containing its record cap holders
    nt = nt.sort_values(["country_id", "max_caps", "total_caps"], ascending=[True, False, False])
    nt["rank_in_country"] = nt.groupby("country_id").cumcount() + 1
    nt["is_senior"] = (nt["rank_in_country"] == 1) & (nt["max_caps"] >= 15)
    cname = countries.set_index("country_id")["name"]
    nt["label"] = np.where(nt["is_senior"], nt["country_id"].map(cname),
                           nt["country_id"].map(cname) + " (youth/other #" + nt["rank_in_country"].astype(str) + ")")
    national_teams = nt[["team_id", "country_id", "label", "is_senior", "share"]].rename(
        columns={"team_id": "national_team_id", "share": "inferred_confidence"})
    national_teams["inferred_confidence"] = national_teams["inferred_confidence"].round(3)
    nat_ids = set(national_teams["national_team_id"])
    state_map = {"CURRENT_NATIONAL_PLAYER": "current", "RECENT_NATIONAL_PLAYER": "recent",
                 "FORMER_NATIONAL_PLAYER": "former", "RETIRED_NATIONAL_PLAYER": "retired"}
    careers = pd.DataFrame({
        "player_id": n["player_id"].astype(int), "national_team_id": n["team_id"].astype(int),
        "caps": pd.to_numeric(n["matches"], errors="coerce").fillna(0).clip(lower=0).astype(int),
        "goals": pd.to_numeric(n["goals"], errors="coerce").fillna(0).clip(lower=0).astype(int),
        "shirt_number": pd.to_numeric(n["shirt_number"], errors="coerce").where(lambda x: x.between(1, 99)).astype("Int64"),
        "career_state": n["career_state"].map(state_map),
    })
    careers = careers[careers["national_team_id"].isin(nat_ids)].drop_duplicates(["player_id", "national_team_id"])
    log_quality("national_teams", rows=len(national_teams), senior_teams=int(national_teams["is_senior"].sum()))
    log_quality("national_team_careers", raw=len(nat), dropped_unknown_player=len(nat) - len(n),
                dropped_duplicates_or_unlabelled_team=len(n) - len(careers), rows=len(careers))

    # ------------------------------------------------------------ teammate links
    tl = mates[mates["player_id"].isin(player_ids) & mates["teammate_player_id"].isin(player_ids)]
    tl = tl[tl["player_id"] != tl["teammate_player_id"]].drop_duplicates(["player_id", "teammate_player_id"])
    teammates = pd.DataFrame({
        "player_id": tl["player_id"].astype(int), "teammate_id": tl["teammate_player_id"].astype(int),
        "ppg": pd.to_numeric(tl["ppg_played_with"], errors="coerce").clip(0, 3).round(2),
        "joint_goal_participation": pd.to_numeric(tl["joint_goal_participation"], errors="coerce").astype("Int64"),
        "minutes_together": pd.to_numeric(tl["minutes_played_with"], errors="coerce").astype("Int64"),
    })
    log_quality("teammate_links", raw=len(mates), rows=len(teammates),
                dropped_teammate_without_profile=len(mates) - len(teammates))

    # -------------------------------------------------------------- club seasons
    cs = cseas.copy()
    n0 = len(cs)
    cs = cs[cs["club_id"].isin(club_ids) & cs["competition_id"].isin(set(comps["competition_id"]))]
    cs = cs.sort_values("season_total_matches", ascending=False).drop_duplicates(["club_id", "season_id", "competition_id"])
    club_seasons = pd.DataFrame({
        "club_id": cs["club_id"].astype(int), "season_start": cs["season_id"].astype(int),
        "competition_id": cs["competition_id"], "rank": cs["season_rank"].astype("Int64"),
        "matches": cs["season_total_matches"].astype(int), "wins": cs["season_wins"].astype(int),
        "draws": cs["season_draws"].astype(int), "losses": cs["season_losses"].astype(int),
        "goals_for": cs["season_goals_for"].astype(int), "goals_against": cs["season_goals_against"].astype(int),
        "points": pd.to_numeric(cs["season_points"], errors="coerce").astype("Int64"),
        "manager_name": cs["season_manager_manager_name"],
    })
    log_quality("club_seasons", raw=n0, rows=len(club_seasons), duplicates_dropped=n0 - len(club_seasons))

    # ------------------------------------------------------------------- write
    print("[clean] writing processed CSVs ...")
    write(countries, "countries")
    write(comps, "competitions")
    write(clubs, "clubs")
    write(aff[aff["parent_club_id"].isin(club_ids) & aff["child_club_id"].isin(club_ids)], "club_affiliations")
    write(agents, "agents")
    write(p, "players")
    write(cit, "player_citizenships")
    write(v[["player_id", "valuation_date", "value_eur"]], "market_valuations")
    write(t, "transfers")
    write(stats_df, "player_season_stats")
    write(injuries, "injuries")
    write(national_teams, "national_teams")
    write(careers, "national_team_careers")
    write(teammates, "teammate_links")
    write(club_seasons, "club_seasons")
    (OUT / "_quality_report.json").write_text(json.dumps(QUALITY, indent=2))
    print(f"[clean] done in {time.time() - t0:.1f}s; quality report -> {OUT / '_quality_report.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
