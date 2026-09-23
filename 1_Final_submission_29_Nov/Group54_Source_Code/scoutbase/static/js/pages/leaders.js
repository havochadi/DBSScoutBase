import { api } from '../api.js';
import { h, clear, fmt, card, table, pageHead, field, linkPlayer, spinner } from '../ui.js';
import { FEATURE_LABEL } from './_event.js';

const METRICS = { goals: 'Goals', np_goals: 'Non-penalty goals', xg: 'Expected goals (xG)', np_xg: 'Non-penalty xG', assists: 'Assists',
  xa: 'Expected assists (xA)', shots: 'Shots', key_passes: 'Key passes', progressive_passes: 'Progressive passes',
  progressive_carries: 'Progressive carries', passes_into_box: 'Passes into box', dribbles_won: 'Dribbles won', pressures: 'Pressures',
  tackles_won: 'Tackles won', interceptions: 'Interceptions', recoveries: 'Ball recoveries', clearances: 'Clearances',
  aerials_won: 'Aerials won', saves: 'Saves', touches: 'Touches' };

export async function render(root) {
  const comps = await api.get('/api/competitions');
  const st = { metric: 'xg', competition: '', per90: false, group: '', min_minutes: 270 };
  const out = h('div');
  const sel = (key, opts, label) => { const el = h('select', { onchange: () => { st[key] = el.value; load(); } },
    opts.map(([v, t]) => h('option', { value: v, selected: String(st[key]) === String(v) }, t))); return h('label', { class: 'field' }, label, el); };
  const per90 = h('input', { type: 'checkbox', onchange: () => { st.per90 = per90.checked; load(); } });
  root.append(
    pageHead('Leaderboards', 'Every leaderboard is one aggregation pipeline over player_match_stats (itself produced by a $group/$out over the event collection): $match → $group → $project (per-90 maths) → $sort → $limit.'),
    h('div', { class: 'filters' },
      sel('metric', Object.entries(METRICS), 'Metric'),
      sel('competition', [['', 'All tournaments'], ...comps.map(c => [c._id, `${c.name} ${c.season}`])], 'Tournament'),
      sel('group', [['', 'All positions'], ['GK', 'Goalkeepers'], ['DEF', 'Defenders'], ['MID', 'Midfielders'], ['ATT', 'Attackers']], 'Position'),
      sel('min_minutes', [[0, 'Any minutes'], [270, '270+ minutes'], [450, '450+ minutes'], [900, '900+ minutes']], 'Minimum'),
      h('label', { class: 'row tight', style: { height: '34px' } }, per90, 'Per 90 minutes')),
    card(null, { engine: 'mongo' }, out));
  async function load() {
    out.classList.add('skeleton');
    const rows = await api.get('/api/leaders', { ...st, competition: st.competition || null, group: st.group || null, limit: 30 });
    clear(out).classList.remove('skeleton');
    out.append(table([
      { label: '#', align: 'r', render: (r, i) => i + 1 },
      { label: 'Player', render: r => r.tm_id ? linkPlayer(r.tm_id, r.name) : h('a', { class: 'link', href: `#/sbplayer/${r._id}` }, r.name) },
      { label: 'Team', key: 'team' }, { label: 'Matches', align: 'r', key: 'matches' },
      { label: 'Minutes', align: 'r', render: r => fmt.num(r.minutes) },
      { label: 'Total', align: 'r', render: r => fmt.num(r.total, Number.isInteger(r.total) ? 0 : 2) },
      { label: st.per90 ? 'Per 90' : METRICS[st.metric], align: 'r', render: r => h('b', {}, fmt.num(r.value, st.per90 || !Number.isInteger(r.value) ? 2 : 0)) },
    ], rows));
  }
  out.append(spinner());
  await load();
}
