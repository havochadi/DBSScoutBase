import { api } from '../api.js';
import { h, clear, fmt, pageHead, field, spinner, empty } from '../ui.js';
import { icon } from '../icons.js';

export async function render(root) {
  const comps = await api.get('/api/competitions');
  let current = comps.find(c => c._id === 'WC2022') || comps[0];
  if (!current) { root.append(pageHead('Match centre'), empty('No competitions available.')); return; }
  const selector = h('select', { onchange: () => {
    current = comps.find(c => c._id === selector.value);
    load();
  } }, comps.map(c => h('option', { value: c._id, selected: current === c }, c.name + ' ' + c.season)));
  const archive = h('section');
  root.className = 'match-centre';
  const total = key => fmt.num(comps.reduce((sum, c) => sum + (c[key] || 0), 0));
  root.append(pageHead('Match centre', 'Explore lineups, shot maps and passing networks.', field('Competition', selector)), archive,
    h('div', { class: 'archive-totals' }, 'Archive totals', h('b', {}, comps.length + ' competitions'),
      h('b', {}, total('matches') + ' matches'), h('b', {}, total('goals') + ' goals'), h('b', {}, total('xg') + ' xG')));

  let version = 0;
  async function load() {
    const selected = current;
    const token = ++version;
    archive.replaceChildren(spinner());
    let rows;
    try { rows = await api.get('/api/matches', { competition: selected._id }); }
    catch (err) {
      if (token === version) archive.replaceChildren(h('p', { role: 'alert' }, err.message), h('button', { class: 'btn', onclick: load }, 'Try again'));
      return;
    }
    if (token !== version) return;
    if (!rows.length) { archive.replaceChildren(empty('No matches in this competition.')); return; }
    const m = rows[0];
    const score = r => r.home.score + ' – ' + r.away.score;
    const afterPlay = r => r.tags?.includes('penalties') ? 'Penalties' : r.tags?.includes('extra-time') ? 'After extra time' : 'Full time';
    const side = t => h('div', { class: 'score-side' }, h('b', {}, t.name), h('small', {}, fmt.num(t.stats?.xg, 2) + ' xG'));
    const spotlight = h('article', { class: 'result-feature' },
      h('div', { class: 'result-edition' }, selected.name + ' ' + selected.season, h('span', {}, m.stage || 'Match')),
      h('div', { class: 'result-scoreline' }, side(m.home), h('div', { class: 'featured-score' }, h('b', {}, score(m)), h('small', {}, afterPlay(m))), side(m.away)),
      h('div', { class: 'result-feature-foot' }, h('time', { datetime: m.date }, fmt.date(m.date)),
        h('a', { class: 'feature-action', href: '#/match/' + m._id }, 'Open match analysis', icon('arrow', 16))));
    const list = h('div', { class: 'fixtures' });
    const rounds = [...new Set(rows.map(r => r.stage).filter(Boolean))];
    const stage = h('select', { onchange: showResults }, h('option', { value: '' }, 'All stages'), rounds.map(r => h('option', { value: r }, r)));
    function showResults() {
      clear(list);
      const grouped = new Map();
      for (const row of rows) {
        if (stage.value && row.stage !== stage.value) continue;
        const name = row.stage || 'Matches';
        if (!grouped.has(name)) grouped.set(name, []);
        grouped.get(name).push(row);
      }
      for (const [name, games] of grouped) list.append(h('section', {}, h('h3', {}, name),
        games.map(r => h('a', { href: '#/match/' + r._id, class: 'fixture' },
          h('time', { datetime: r.date }, fmt.date(r.date)),
          side(r.home), h('span', { class: 'fixture-score' }, h('b', {}, score(r)), h('small', {}, afterPlay(r))), side(r.away), icon('outward', 14)))));
    }
    showResults();
    archive.replaceChildren(spotlight, h('header', { class: 'section-line' }, h('h2', {}, 'Results'), field('Stage', stage)), list);
  }
  await load();
}
