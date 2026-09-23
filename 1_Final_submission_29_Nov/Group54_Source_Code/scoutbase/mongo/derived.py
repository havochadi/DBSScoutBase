"""MongoDB documents derived from PostgreSQL rows.

One definition is shared by the initial load (etl/load_mongo.py), incremental and full
synchronisation (app/sync.py) and the benchmark's live relational assembly
(benchmarks/workloads.py), so all three produce exactly the same player document.
"""
from __future__ import annotations

from datetime import datetime, timezone

# one denormalised document per valued player: club, nationalities, full value history,
# transfers and injuries embedded (SQL/JSON functions do the nesting inside PostgreSQL)
PLAYER_DOC_SQL = """
SELECT json_build_object(
    '_id', p.player_id, 'name', p.name, 'search', p.search_text, 'dob', p.date_of_birth, 'position', p.position,
    'group', p.position_group, 'foot', p.foot, 'height', p.height_cm,
    'club', json_build_object('id', c.club_id, 'name', c.name, 'league', c.league_id),
    'nationalities', (SELECT json_agg(co.name ORDER BY pc.is_primary DESC, co.name)
                      FROM player_citizenships pc JOIN countries co USING (country_id)
                      WHERE pc.player_id = p.player_id),
    'market', json_build_object(
        'current', p.market_value_eur, 'peak', p.peak_value_eur,
        'history', (SELECT json_agg(json_build_object('d', v.valuation_date, 'v', v.value_eur)
                                    ORDER BY v.valuation_date)
                    FROM market_valuations v WHERE v.player_id = p.player_id)),
    'transfers', (SELECT json_agg(json_build_object('date', t.transfer_date, 'kind', t.kind,
                            'from', json_build_object('id', t.from_club_id, 'name', fc.name),
                            'to', json_build_object('id', t.to_club_id, 'name', tc.name),
                            'fee', t.fee_eur, 'value', t.market_value_eur) ORDER BY t.transfer_date, t.transfer_id)
                  FROM transfers t JOIN clubs fc ON fc.club_id = t.from_club_id
                  JOIN clubs tc ON tc.club_id = t.to_club_id WHERE t.player_id = p.player_id),
    'injuries', (SELECT json_agg(json_build_object('injury', i.injury, 'from', i.from_date,
                            'to', i.end_date, 'days', i.days_missed) ORDER BY i.from_date, i.injury_id)
                 FROM injuries i WHERE i.player_id = p.player_id)) AS doc
FROM players p LEFT JOIN clubs c ON c.club_id = p.current_club_id
WHERE p.market_value_eur > 0"""

PLAYER_DOCS_BY_ID_SQL = PLAYER_DOC_SQL + " AND p.player_id = ANY(%s)"
PLAYER_DOC_ONE_SQL = PLAYER_DOC_SQL + " AND p.player_id = %s"

# adjacency lists for $graphLookup (teammate_links stores each edge once, one way)
_GRAPH_SQL = """
SELECT e.a AS player_id, p.name, array_agg(DISTINCT e.b) AS mates
FROM (SELECT player_id AS a, teammate_id AS b FROM teammate_links {w1}
      UNION ALL SELECT teammate_id, player_id FROM teammate_links {w2}) e
JOIN players p ON p.player_id = e.a
GROUP BY e.a, p.name"""
GRAPH_SQL = _GRAPH_SQL.format(w1="", w2="")
GRAPH_BY_ID_SQL = _GRAPH_SQL.format(w1="WHERE player_id = ANY(%(ids)s)", w2="WHERE teammate_id = ANY(%(ids)s)")


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc) if value else None


def player_doc(raw: dict) -> dict:
    """Turn one row of PLAYER_DOC_SQL into a MongoDB document (dates become BSON dates)."""
    raw["dob"] = _dt(raw["dob"])
    raw["market"]["history"] = [{"d": _dt(h["d"]), "v": h["v"]} for h in raw["market"]["history"] or []]
    raw["transfers"] = [{**t, "date": _dt(t["date"])} for t in raw["transfers"] or []]
    raw["injuries"] = [{**i, "from": _dt(i["from"]), "to": _dt(i["to"])} for i in raw["injuries"] or []]
    return raw


def graph_doc(pid: int, name: str, mates: list[int]) -> dict:
    return {"_id": pid, "name": name, "mates": mates}
