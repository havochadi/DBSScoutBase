// Shared rendering of a StatsBomb event-data profile (MongoDB documents).
import { h, clear, fmt, card, table, empty, spinner } from '../ui.js';
import { api } from '../api.js';
import { radar, chartBox, theme } from '../charts.js';
import { pitch, shotMap, heatmap, passNetwork } from '../pitch.js';

export const FEATURE_LABEL = {
  np_xg: 'Non-penalty xG', shots: 'Shots', xa: 'Expected assists', key_passes: 'Key passes', passes: 'Passes',
  pass_pct: 'Pass accuracy', progressive_passes: 'Progressive passes', progressive_carries: 'Progressive carries',
  passes_into_box: 'Passes into box', crosses: 'Crosses', dribbles_won: 'Dribbles won', touches: 'Touches',
  pressures: 'Pressures', tackles_won: 'Tackles won', interceptions: 'Interceptions', recoveries: 'Recoveries',
  clearances: 'Clearances', aerials_won: 'Aerials won', saves: 'Saves',
};
const RADAR_KEYS = ['np_xg', 'xa', 'key_passes', 'progressive_passes', 'progressive_carries', 'dribbles_won',
  'pressures', 'tackles_won', 'interceptions', 'aerials_won'];
const GK_KEYS = ['saves', 'passes', 'pass_pct', 'progressive_passes', 'recoveries', 'clearances', 'touches'];

export function eventProfile(data, { onMatch, playerId = null } = {}) {
  if (!data) return empty('No StatsBomb event data for this player — they did not appear in the five tournaments loaded (World Cup 2022, Euro 2024, Copa América 2024, AFCON 2023, Bundesliga 2023/24).');
  const p = data.profile;
  const keys = p.group === 'GK' ? GK_KEYS : RADAR_KEYS;
  const pct = p.pct || {};
  const wrap = h('div', { class: 'grid g2' });

  const summary = card('Style profile', { sub: `${p.matches} matches · ${fmt.num(p.minutes)} minutes · ${p.position}`, engine: 'mongo' },
    h('div', { class: 'chips', style: { marginBottom: '10px' } },
      (p.style || []).length ? p.style.map(s => h('span', { class: 'pill brand' }, s)) : h('span', { class: 'muted' }, 'No standout (90th-percentile) trait yet'),
      p.competitions.map(c => h('span', { class: 'pill' }, c))),
    Object.keys(pct).length ? (() => {
      const { wrap: w, canvas } = chartBox(300);
      setTimeout(() => radar(canvas, keys.map(k => FEATURE_LABEL[k]), [{ label: p.name, data: keys.map(k => Math.round((pct[k] || 0) * 100)) }]), 0);
      return w;
    })() : h('p', { class: 'muted' }, 'Fewer than 270 minutes: percentiles need a larger sample.'),
    h('p', { class: 'muted', style: { fontSize: '12px', margin: '6px 0 0' } },
      `Percentile rank per 90 minutes against all ${p.group} players with 270+ minutes (computed during the MongoDB load).`));

  const per90 = card('Per 90 minutes', { engine: 'mongo' },
    table([
      { label: 'Metric', render: r => FEATURE_LABEL[r.k] || r.k },
      { label: 'Per 90', align: 'r', render: r => r.k === 'pass_pct' ? `${fmt.num(r.v, 1)}%` : fmt.num(r.v, 2) },
      { label: 'Total', align: 'r', render: r => r.k === 'pass_pct' ? '–' : fmt.num(p.totals[r.k], r.k.includes('x') ? 2 : 0) },
      { label: 'Percentile', render: r => pct[r.k] === undefined ? '–' : h('div', { class: 'row tight', style: { flexWrap: 'nowrap' } },
        h('div', { class: 'bar-meter', style: { width: '90px' } }, h('i', { style: { width: `${pct[r.k] * 100}%`, background: 'var(--pg)' } })),
        h('span', { class: 'num' }, Math.round(pct[r.k] * 100))) },
    ], (p.group === 'GK' ? GK_KEYS : Object.keys(FEATURE_LABEL).filter(k => k !== 'saves')).map(k => ({ k, v: p.per90[k] }))));

  const t = theme();
  const pz = pitch();
  shotMap(pz.data, data.shots, { color: () => t.pg });
  const goals = data.shots.filter(s => s.outcome === 'Goal').length;
  const xg = data.shots.reduce((a, s) => a + (s.xg || 0), 0);
  const shots = card('Shot map', { sub: `${data.shots.length} shots · ${goals} goals · ${fmt.num(xg, 2)} xG (size = xG, filled = goal)`, engine: 'mongo' },
    h('div', { class: 'pitch-wrap' }, pz.svg));

  const log = card('Match log', { sub: 'player_match_stats, built with $group → $out', engine: 'mongo' },
    table([
      { label: 'Date', render: r => r.date },
      { label: 'Opponent', render: r => onMatch ? h('a', { class: 'link', href: `#/match/${r.match_id}` }, r.opponent) : r.opponent },
      { label: 'Comp', key: 'competition' },
      { label: 'Min', align: 'r', render: r => Math.round(r.minutes || 0) },
      { label: 'G', align: 'r', render: r => r.stats.goals },
      { label: 'A', align: 'r', render: r => r.stats.assists },
      { label: 'xG', align: 'r', render: r => fmt.num(r.stats.xg, 2) },
      { label: 'xA', align: 'r', render: r => fmt.num(r.stats.xa, 2) },
      { label: 'Prog P', align: 'r', render: r => r.stats.progressive_passes },
      { label: 'Press', align: 'r', render: r => r.stats.pressures },
    ], data.matches, { onRowClick: playerId ? (r) => showNetwork(r) : null }));

  // his team's passing structure in one match: a $facet pipeline over that match's events
  const netBody = h('div');
  const network = playerId && data.matches.length ? card('Team passing network', {
    sub: 'click a match in the log · $facet over the match events: average positions (nodes) and passing pairs (lines)', subTech: true, engine: 'mongo' }, netBody) : null;
  async function showNetwork(m) {
    clear(netBody).append(spinner());
    try {
      const r = await api.get(`/api/players/${playerId}/matches/${m.match_id}/passnetwork`);
      const pz = pitch();
      passNetwork(pz.data, r.nodes, r.edges, t.pg, { highlight: r.sb_player_id, highlightLabel: data.profile.name.split(' ').slice(-1)[0] });
      clear(netBody).append(
        h('p', { class: 'network-title' }, h('b', {}, `${r.team.name} vs ${r.opponent}`), h('span', { class: 'muted' }, ` · ${r.competition} · ${r.date}`)),
        h('div', { class: 'pitch-wrap' }, pz.svg),
        h('p', { class: 'muted small' }, `Completed passes until ${r.until_minute < 200 ? `the first substitution (${r.until_minute}′)` : 'full time'}; pairs with 3+ passes. `,
          h('span', { class: 'swatch', style: { background: 'var(--mongo)' } }), `${data.profile.name.split(' ').slice(-1)[0]} highlighted.`));
      for (const tr of log.querySelectorAll('tbody tr')) tr.classList.toggle('selected', tr.dataset.match === String(m.match_id));
    } catch (e) { clear(netBody).append(empty(e.message)); }
  }
  let heat = null;
  if (data.heatmap && data.heatmap.length) {
    const hz = pitch({ stripes: false });
    // events on the touchline or goal line (x = 120, y = 80) fall into a 13th/9th bin: fold them back in
    const cells = {};
    for (const c of data.heatmap) {
      const x = Math.min(11, Math.max(0, c.x)), y = Math.min(7, Math.max(0, c.y)), k = `${x},${y}`;
      cells[k] = { x, y, n: (cells[k] ? cells[k].n : 0) + c.n };
    }
    heatmap(hz.data, Object.values(cells), { color: t.pg });
    const total = data.heatmap.reduce((a, c) => a + c.n, 0);
    heat = card('Where he is on the ball', { sub: `${fmt.num(total)} events in 10 × 10-yard zones · aggregation pipeline ($floor + $group) in MongoDB`, subTech: true, engine: 'mongo' },
      h('div', { class: 'pitch-wrap' }, hz.svg));
  }
  if (network) {
    [...log.querySelectorAll('tbody tr')].forEach((tr, i) => { tr.dataset.match = String(data.matches[i].match_id); });
    showNetwork(data.matches[0]);
  }
  wrap.append(summary, ...(heat ? [heat, shots] : [shots]), per90, log, ...(network ? [network] : []));
  return wrap;
}
