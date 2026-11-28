"""Render the ER diagrams (from the live PostgreSQL catalog) and the MongoDB document model.

    python docs/diagrams/make_diagrams.py        # needs Graphviz ("dot") and a built database
    DOT=C:/path/to/dot.exe python docs/diagrams/make_diagrams.py   # a dot that is not on PATH

Outputs (next to this file), each as .dot, .svg and .png:
  er_full            every table (the appendix's full schema)
  er_area_<n>        one focused diagram per subject area: its tables in full, plus the tables
                     they reference from other areas (keys only) - readable at page size
  er_core, er_core_compact   the core entities (report body)
  mongo_model        the MongoDB document model
The ER diagrams are generated from pg_catalog, so they always match the real schema.
Notation: crow's foot. A bar = exactly one, a circle = zero, a crow = many.
"""
from __future__ import annotations

import html
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

import psycopg  # noqa: E402

from app.config import settings  # noqa: E402

# Calibri as in the report; Carlito is its metric twin on Linux
FONT = os.environ.get("DIAGRAM_FONT") or ("Calibri" if sys.platform == "win32" else "Carlito")
DOT = os.environ.get("DOT", "dot")
INK, INK2, MUTED, LINE = "#1d1d1b", "#52514e", "#8a8984", "#9d9c96"
GROUPS = {   # name: (header colour, tint, tables)
    "Reference data": ("#dbe7f7", "#f4f8fd", ["countries", "competitions", "clubs", "club_affiliations",
                                               "club_seasons", "agents", "national_teams"]),
    "Players, careers and the market": ("#fde2d6", "#fef6f2", [
        "players", "player_citizenships", "market_valuations", "transfers", "player_club_spells",
        "player_season_stats", "injuries", "national_team_careers", "teammate_links"]),
    "Recruitment: pipeline and transfer plans": ("#dcefdc", "#f4faf4", [
        "pipeline_transitions", "targets", "target_events", "transfer_plans", "plan_slots", "plan_departures",
        "formations", "slot_roles", "position_fit", "formation_slots"]),
    "AI fair value": ("#e3f1f4", "#f5fafb", ["ai_valuations"]),
    "Users, audit and synchronisation": ("#ece4f5", "#f8f5fb", ["app_users", "audit_log", "app_settings",
                                                                 "idempotency_keys", "sync_outbox"]),
    "Links to MongoDB (StatsBomb ids)": ("#f3ecd2", "#fbf8ee", ["sb_player_links", "sb_team_links"]),
}
CORE = ["countries", "competitions", "clubs", "players", "player_citizenships", "market_valuations", "transfers",
        "player_club_spells", "injuries", "teammate_links", "app_users", "targets", "target_events",
        "pipeline_transitions", "transfer_plans", "plan_slots", "plan_departures", "formation_slots",
        "ai_valuations", "sb_player_links"]
INTERESTING = ("range", "json", "citext", "[]", "position_group", "foot_type", "transfer_kind", "competition_kind",
               "national_state", "user_role", "eur", "season_year", "timestamp", "numeric", "boolean", "bytea", "uuid")
TYPE_SHORT = {"character varying": "varchar", "timestamp with time zone": "timestamptz", "double precision": "float8",
              "integer": "int", "boolean": "bool", "timestamp without time zone": "timestamp"}


def catalog(conn):
    cols = {}
    for rel, name, typ, notnull, gen, is_pk in conn.execute("""
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attgenerated <> '',
               coalesce(a.attnum = ANY (i.indkey::smallint[]), false)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        LEFT JOIN pg_index i ON i.indrelid = c.oid AND i.indisprimary
        WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
        ORDER BY c.relname, a.attnum"""):
        cols.setdefault(rel, []).append({"name": name, "type": typ, "notnull": notnull, "generated": gen, "pk": is_pk})
    fks = []
    for child, parent, child_cols, nullable, one_to_one in conn.execute("""
        SELECT c.conrelid::regclass::text, c.confrelid::regclass::text,
               array_agg(a.attname ORDER BY k.ord), bool_or(NOT a.attnotnull),
               EXISTS (SELECT 1 FROM pg_index u WHERE u.indrelid = c.conrelid AND u.indisunique
                        AND u.indpred IS NULL AND u.indkey::smallint[] @> c.conkey AND u.indkey::smallint[] <@ c.conkey)
        FROM pg_constraint c
        CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY k(attnum, ord)
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
        WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace
          AND NOT EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.conrelid)
        GROUP BY c.oid, c.conrelid, c.confrelid, c.conkey"""):
        fks.append({"child": child, "parent": parent, "cols": child_cols, "nullable": nullable, "one": one_to_one})
    partitions = conn.execute("""SELECT count(*) FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent
                                 WHERE p.relname = 'market_valuations'""").fetchone()[0]
    return cols, fks, partitions


def short_type(t: str) -> str:
    for long, short in TYPE_SHORT.items():
        if t.startswith(long):
            return short + t[len(long):]
    return t


def table_label(name, columns, fk_cols, header, tint, limit, note=""):
    keyed = [c for c in columns if c["pk"] or c["name"] in fk_cols]
    others = [c for c in columns if c not in keyed]
    others.sort(key=lambda c: (not any(k in c["type"] for k in INTERESTING) and not c["generated"],
                               columns.index(c)))
    shown = keyed + others[:max(0, limit - len(keyed))]
    shown.sort(key=columns.index)
    rows = []
    for c in shown:
        tag = "PK FK" if c["pk"] and c["name"] in fk_cols else "PK" if c["pk"] else "FK" if c["name"] in fk_cols else ""
        typ = short_type(c["type"]) + (" (generated)" if c["generated"] else "")
        name_html = f"<B>{html.escape(c['name'])}</B>" if c["pk"] else html.escape(c["name"])
        tag_html = f'<FONT POINT-SIZE="9" COLOR="{MUTED}">{tag}</FONT>' if tag else " "
        rows.append(f'<TR><TD ALIGN="LEFT" WIDTH="30">{tag_html}</TD>'
                    f'<TD ALIGN="LEFT">{name_html}</TD>'
                    f'<TD ALIGN="LEFT"><FONT COLOR="{INK2}">{html.escape(typ)}</FONT></TD></TR>')
    hidden = len(columns) - len(shown)
    if hidden > 0:
        rows.append(f'<TR><TD></TD><TD ALIGN="LEFT" COLSPAN="2"><FONT POINT-SIZE="9" COLOR="{MUTED}">'
                    f'+ {hidden} more column{"s" if hidden > 1 else ""}</FONT></TD></TR>')
    title = html.escape(name) + (f' <FONT POINT-SIZE="9" COLOR="{INK2}">{html.escape(note)}</FONT>' if note else "")
    return (f'<<TABLE BORDER="1" COLOR="{LINE}" CELLBORDER="0" CELLSPACING="0" CELLPADDING="3" BGCOLOR="{tint}">'
            f'<TR><TD COLSPAN="3" BGCOLOR="{header}" ALIGN="LEFT"><B>{title}</B></TD></TR>'
            + "".join(rows) + "</TABLE>>")


def er_dot(cols, fks, partitions, tables, limit, title, fontsize=11, show_legend=True, rankdir='TB', context=()):
    """`context`: tables from other subject areas drawn with their key columns only, so a
    focused diagram still shows what its tables refer to."""
    fk_cols = {}
    for fk in fks:
        fk_cols.setdefault(fk["child"], set()).update(fk["cols"])
    sep = 'nodesep=0.3, ranksep=0.75' if rankdir == 'TB' else 'nodesep=0.15, ranksep=0.55'
    out = [f'digraph ER {{ graph [rankdir={rankdir}, splines=spline, {sep}, pad=0.3, '
           f'fontname="{FONT}", fontsize=20, labelloc=t, '
           + (f'label=<<B>{html.escape(title)}</B>>, ' if title else '') + 'bgcolor="white"];',
           f'node [shape=plaintext, fontname="{FONT}", fontsize={fontsize}, fontcolor="{INK}"];',
           f'edge [color="{LINE}", penwidth=1.1, arrowsize=0.9, dir=both];']
    # tables are coloured by subject area instead of boxed into clusters: the layout then follows the
    # foreign-key hierarchy (parents above children), which keeps the lines short
    for group, (header, tint, members) in GROUPS.items():
        for t in members:
            if t in tables:
                note = f"(partitioned by date into {partitions})" if t == "market_valuations" else ""
                keys_only = t in context
                out.append(f'"{t}" [label={table_label(t, cols[t], fk_cols.get(t, set()), header, tint, 1 if keys_only else limit, note)}];')
    for fk in fks:
        if fk["child"] not in tables or fk["parent"] not in tables:
            continue
        tail = "teeodot" if fk["nullable"] else "teetee"          # parent end: zero-or-one / exactly-one
        head = "teeodot" if fk["one"] else "crowodot"             # child end: 1:1 or zero-or-many
        style = ', style="dashed"' if fk["nullable"] else ""
        out.append(f'"{fk["parent"]}" -> "{fk["child"]}" [arrowtail={tail}, arrowhead={head}{style}, '
                   f'tooltip="{fk["child"]}({", ".join(fk["cols"])}) -> {fk["parent"]}"];')
    areas = "".join(f'<TR><TD BGCOLOR="{h}" WIDTH="18"> </TD><TD ALIGN="LEFT" COLSPAN="2">{html.escape(g)}</TD></TR>'
                    for g, (h, _t, members) in GROUPS.items() if any(m in tables for m in members))
    legend = (f'<<TABLE BORDER="1" COLOR="{LINE}" CELLBORDER="0" CELLPADDING="4" BGCOLOR="white">'
              f'<TR><TD ALIGN="LEFT" COLSPAN="3"><B>Legend (crow\'s foot notation)</B></TD></TR>'
              f'<TR><TD ALIGN="LEFT" COLSPAN="2">bar ... crow</TD><TD ALIGN="LEFT">one parent : zero-or-many children (1:N)</TD></TR>'
              f'<TR><TD ALIGN="LEFT" COLSPAN="2">dashed line</TD><TD ALIGN="LEFT">optional parent (nullable foreign key)</TD></TR>'
              f'<TR><TD ALIGN="LEFT" COLSPAN="2">bar ... bar</TD><TD ALIGN="LEFT">one-to-one (unique foreign key)</TD></TR>'
              f'<TR><TD ALIGN="LEFT" COLSPAN="2">M:N</TD><TD ALIGN="LEFT">resolved by junction tables: player_citizenships, targets (clubs x players),<BR ALIGN="LEFT"/>'
              f'plan_slots, plan_departures, teammate_links (self M:N), national_team_careers, player_club_spells</TD></TR>'
              f'<TR><TD ALIGN="LEFT" COLSPAN="2">PK / FK</TD><TD ALIGN="LEFT">primary / foreign key column (bold = primary key)</TD></TR>'
              + areas + '</TABLE>>')
    if show_legend:
        out.append(f'legend [label={legend}];')
    out.append("}")
    return "\n".join(out)


MONGO = [
    # (collection, header note, rows: (indent, field, type), group) - checked against real documents
    ("matches", "233 docs · $jsonSchema validated", [
        (0, "_id", "int (StatsBomb match id)"), (0, "competition", "{ key, id, name, season_id, season }"),
        (0, "date, kick_off, stage, week", "string, string, string, int"), (0, "stadium, referee", "{ id, name, country }"),
        (0, "home / away", "object (embedded)"), (1, "team_id, name, score", "int, string, int"),
        (1, "managers", "array of { id, name, country }"), (1, "lineup", "array (embedded, max 40)"),
        (2, "player_id, tm_id", "int, int (link to PostgreSQL)"), (2, "name, nickname, jersey", "string, string, int"),
        (2, "starter, minutes, position", "bool, double, string"), (2, "positions, cards", "array, array"),
        (1, "stats", "{ shots, on_target, xg, passes, possession … }"),
        (0, "tags", "[ 'final', 'knockout', 'extra-time', … ]")], "src"),
    ("events", "823,553 docs · $jsonSchema validated", [
        (0, "_id", "string (event UUID)"), (0, "match_id", "int → matches._id"),
        (0, "idx, period, minute, second", "int"), (0, "type", "'Pass' | 'Shot' | 'Pressure' | … (33 types)"),
        (0, "team, possession_team", "{ id, name }"), (0, "player", "{ id, name, tm_id }"),
        (0, "loc, end_loc", "[x, y] doubles (2d index)"), (0, "play_pattern, position, outcome", "string"),
        (0, "comp", "string (denormalised from match)"), (0, "pass | shot | carry | duel | …", "object, only for that type"),
        (1, "shot.statsbomb_xg, technique", "double, string"), (1, "shot.freeze_frame", "array of { loc, player, teammate }"),
        (1, "pass.recipient, length, height", "{ id, name }, double, string"),
        (0, "xg, is_goal, penalty", "double, bool, bool (derived)"), (0, "progressive, into_box", "bool (derived)"),
        (0, "related", "[ event ids ]")], "src"),
    ("player_match_stats", "7,245 docs · $group → $out", [
        (0, "_id", "{ match_id, player_id } (compound)"), (0, "player", "{ id, tm_id, name, full_name }"),
        (0, "team", "{ id, name }"), (0, "competition, date, opponent", "string"),
        (0, "minutes, starter, position, group", "double, bool, string, string"),
        (0, "stats", "{ passes, shots, xg, xa, pressures, … 30 keys }")], "derived"),
    ("player_profiles", "1,985 docs · per-player style profile", [
        (0, "_id, tm_id", "int (StatsBomb id), int | null"), (0, "name, group, position", "string"),
        (0, "teams, competitions", "[ string ]"), (0, "matches, minutes", "int, double"),
        (0, "totals, per90", "{ same 30 metrics }"), (0, "by_competition", "array of { competition, xg, … }"),
        (0, "pct", "{ metric: percentile 0-100 }"), (0, "vector, vector_features", "array<double> (z-scores), [ string ]"),
        (0, "style", "[ 'Ball progressor', … ]")], "derived"),
    ("player_docs", "33,590 docs · kept in step with PostgreSQL", [
        (0, "_id", "int (= players.player_id)"), (0, "name, search", "string, accent-free text (indexed)"),
        (0, "dob, position, group", "date, string, string"),
        (0, "foot, height", "string, int"), (0, "club", "{ id, name, league }"), (0, "nationalities", "[ string ]"),
        (0, "market", "{ current, peak, history }"), (1, "history", "array of { d, v } (embedded)"),
        (0, "transfers", "array of { date, kind, from, to, fee, value }"),
        (0, "injuries", "array of { injury, from, to, days }"), (0, "synced_at", "date (last outbox sync)")], "derived"),
    ("teammate_graph", "81,634 docs · adjacency lists", [
        (0, "_id", "int (players.player_id)"), (0, "name", "string"), (0, "mates", "[ int ] → teammate_graph._id"),
        (0, "synced_at", "date")], "derived"),
    ("scouting_reports", "user documents · validated · text index", [
        (0, "_id", "ObjectId"), (0, "player", "{ tm_id, sb_id, name, position, deleted_at? }"),
        (0, "author", "{ user_id, username, club_id }"), (0, "overall, potential", "int 1-10"),
        (0, "verdict", "'Sign' | 'Monitor' | 'Pass'"), (0, "summary, strengths, weaknesses", "string, [ string ]"),
        (0, "tags", "[ string ] (multikey index)"), (0, "ratings", "{ any_key: 1-10 } (flexible)"),
        (0, "matches_watched", "array of { match_id, note, rating }"), (0, "visibility", "'team' (author's club) | 'private'"),
        (0, "source", "'manual' | 'auto-draft'"),
        (0, "version, revisions", "int, array max 20 (one update pipeline)"), (0, "idempotency", "{ key, hash } (unique per author)"),
        (0, "created_at, updated_at", "date")], "app"),
    ("activity_feed", "capped: 2 MB / 5,000 docs · validated", [
        (0, "ts", "date"), (0, "user, action", "string"), (0, "audience", "'public' | 'club' | 'private'"),
        (0, "club_id", "int (required when audience = 'club')"),
        (0, "details", "object (any shape)")], "app"),
    ("ml_models", "model registry · validated · one active per name", [
        (0, "_id", "'fair-value-YYYYMMDD-HHMMSS'"), (0, "name, active", "string, bool (partial unique index)"),
        (0, "algorithm", "{ type, library, params{}, quantiles[] }"),
        (0, "training", "{ rows, folds, features[], feature_groups{} }"),
        (0, "metrics, baselines", "{ r2_log, median_ape, coverage, … }"),
        (0, "by_position_group, by_league_level", "array of { group, n, metrics }"),
        (0, "feature_importance, calibration", "array, array"), (0, "residuals", "{ bin_edges_log[], counts[] }")], "app"),
]
MONGO_COLOURS = {"src": ("#fde2d6", "#fef6f2"), "derived": ("#f3ecd2", "#fbf8ee"), "app": ("#dcefdc", "#f4faf4")}


def mongo_dot():
    out = [f'digraph M {{ graph [rankdir=LR, splines=spline, nodesep=0.3, ranksep=1.0, pad=0.3, fontname="{FONT}", '
           f'fontsize=20, labelloc=t, label=<<B>MongoDB document model (database scoutbase)</B>>];',
           f'node [shape=plaintext, fontname="{FONT}", fontsize=11, fontcolor="{INK}"];',
           f'edge [color="{LINE}", penwidth=1.2, fontname="{FONT}", fontsize=10, fontcolor="{INK2}"];']
    clusters = {"src": "Match data (StatsBomb)", "derived": "Derived by aggregation pipelines",
                "app": "Application documents"}
    for key, label in clusters.items():
        out.append(f'subgraph cluster_{key} {{ label=<<B>{label}</B>>; fontsize=13; fontcolor="{INK2}"; '
                   f'style="rounded"; color="#d9d8d2"; margin=14;')
        for name, note, rows, grp in MONGO:
            if grp != key:
                continue
            header, tint = MONGO_COLOURS[grp]
            body = "".join(
                f'<TR><TD ALIGN="LEFT">{"&nbsp;&nbsp;&nbsp;&nbsp;" * ind}{"↳ " if ind else ""}{html.escape(f)}</TD>'
                f'<TD ALIGN="LEFT"><FONT COLOR="{INK2}">{html.escape(t)}</FONT></TD></TR>' for ind, f, t in rows)
            out.append(f'"{name}" [label=<<TABLE BORDER="1" COLOR="{LINE}" CELLBORDER="0" CELLSPACING="0" '
                       f'CELLPADDING="3" BGCOLOR="{tint}"><TR><TD COLSPAN="2" BGCOLOR="{header}" ALIGN="LEFT"><B>'
                       f'{name}</B> <FONT POINT-SIZE="9" COLOR="{INK2}">{html.escape(note)}</FONT></TD></TR>{body}'
                       f'</TABLE>>];')
        out.append("}")
    out.append(f'pg [label=<<TABLE BORDER="1" COLOR="#2a78d6" CELLBORDER="0" CELLPADDING="6" BGCOLOR="#eef4fc">'
               f'<TR><TD><B>PostgreSQL</B></TD></TR><TR><TD>players · clubs · transfers<BR/>market_valuations · '
               f'sb_player_links<BR/>targets · transfer_plans · ai_valuations<BR/>sync_outbox → sync worker</TD></TR></TABLE>>];')
    edges = [
        ("events", "matches", "match_id (reference)", "solid"),
        ("events", "player_match_stats", "$group → $out\n+ $lookup (xA)", "bold"),
        ("player_match_stats", "player_profiles", "$group, per-90,\npercentiles", "bold"),
        ("pg", "player_docs", "outbox sync\n(json_build_object)", "dashed"),
        ("pg", "teammate_graph", "outbox sync\n(teammate_links)", "dashed"),
        ("teammate_graph", "teammate_graph", "$graphLookup", "solid"),
        ("scouting_reports", "pg", "player.tm_id,\nauthor.club_id", "dashed"),
        ("ml_models", "pg", "_id = ai_valuations.model_version", "dashed"),
        ("events", "pg", "player.tm_id (entity resolution)", "dashed"),
    ]
    for a, b, label, style in edges:
        text = label.replace("\n", "\\n")
        out.append(f'"{a}" -> "{b}" [label="{text}", style="{style}"];')
    out.append("}")
    return "\n".join(out)


def render(dot_src: str, stem: str) -> None:
    (HERE / f"{stem}.dot").write_text(dot_src, encoding="utf-8")
    for fmt, extra in (("svg", []), ("png", ["-Gdpi=170"])):
        subprocess.run([DOT, f"-T{fmt}", *extra, "-o", str(HERE / f"{stem}.{fmt}"), str(HERE / f"{stem}.dot")],
                       check=True)
    print("wrote", stem)


def main() -> int:
    with psycopg.connect(settings().pg_admin_db_dsn) as conn:
        cols, fks, partitions = catalog(conn)
    all_tables = [t for g in GROUPS.values() for t in g[2] if t in cols]
    missing = sorted(set(cols) - set(all_tables))
    if missing:
        print("tables not placed in a group:", missing)
    render(er_dot(cols, fks, partitions, set(all_tables), limit=9,
                  title=f"Scoutbase relational schema - {len(all_tables)} tables, {len(fks)} foreign keys"), "er_full")
    # one readable diagram per subject area: its own tables in full, plus the tables they
    # reference from other areas with their keys only
    for n, (group, (_h, _t, members)) in enumerate(GROUPS.items(), start=1):
        own = {t for t in members if t in cols}
        parents = {fk["parent"] for fk in fks if fk["child"] in own} - own
        render(er_dot(cols, fks, partitions, own | parents, limit=12, title=f"{n}. {group}",
                      show_legend=False, context=parents), f"er_area_{n}")
    render(er_dot(cols, fks, partitions, set(CORE), limit=7, title="Scoutbase relational schema - core entities"),
           "er_core")
    # compact variant for the report body: key columns only, larger type, legend in the caption
    render(er_dot(cols, fks, partitions, set(CORE), limit=4, title="", fontsize=18, show_legend=False, rankdir="LR"),
           "er_core_compact")
    render(mongo_dot(), "mongo_model")
    return 0


if __name__ == "__main__":
    sys.exit(main())
