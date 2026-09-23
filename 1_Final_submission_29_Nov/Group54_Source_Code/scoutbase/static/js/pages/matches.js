import { api } from '../api.js';
import { h, clear, fmt, card, pageHead, seg, tile, spinner, empty } from '../ui.js';

export async function render(root) {
  const comps = await api.get('/api/competitions');
  let current = 'WC2022';
  const list = h('div');
  const load = async () => {
    list.classList.add('skeleton');
    const rows = await api.get('/api/matches', { competition: current });
    clear(list).classList.remove('skeleton');
    const byStage = {};
    for (const m of rows) (byStage[m.stage || 'Matches'] ||= []).push(m);
    for (const [stage, ms] of Object.entries(byStage)) {
      list.append(h('h3', { style: { margin: '18px 0 8px' } }, stage),
        h('div', { class: 'grid g3' }, ms.map(m => h('div', { class: 'match-card', onclick: () => { location.hash = `#/match/${m._id}`; } },
          h('span', { class: 't r' }, m.home.name), h('span', { class: 's' }, `${m.home.score} – ${m.away.score}`), h('span', { class: 't' }, m.away.name),
          h('div', { class: 'x' }, h('span', {}, `xG ${fmt.num(m.home.stats?.xg, 2)}`), h('span', {}, `${fmt.date(m.date)}${(m.tags || []).includes('penalties') ? ' · pens' : (m.tags || []).includes('extra-time') ? ' · AET' : ''}`),
            h('span', {}, `xG ${fmt.num(m.away.stats?.xg, 2)}`))))));
    }
  };
  const c = comps.find(x => x._id === current);
  root.append(
    pageHead('Match centre', '233 matches of StatsBomb open event data stored as MongoDB documents: lineups embedded in each match, ~3,500 heterogeneous events per match in their own collection.'),
    h('div', { class: 'grid g4', style: { marginBottom: '16px' } },
      tile('Competitions', comps.length, 'five tournaments/seasons', 'mongo'),
      tile('Matches', fmt.num(comps.reduce((a, x) => a + (x.matches || 0), 0)), 'with embedded lineups', 'mongo'),
      tile('Goals', fmt.num(comps.reduce((a, x) => a + (x.goals || 0), 0)), '$group over match documents', 'mongo'),
      tile('Expected goals', fmt.num(comps.reduce((a, x) => a + (x.xg || 0), 0), 0), 'StatsBomb xG model', 'mongo')),
    h('div', { class: 'row', style: { marginBottom: '6px' } }, seg(comps.map(x => [x._id, `${x.name} ${x.season}`]), current, (k) => { current = k; load(); })),
    list);
  list.append(spinner());
  await load();
}
