import { api } from '../api.js';
import { h, clear, fmt, card, table, pageHead, debounce, field, spinner } from '../ui.js';

export async function render(root) {
  const filters = await api.get('/api/players/filters');
  const out = h('div');
  const q = h('input', { type: 'search', placeholder: 'Club name (fuzzy)', style: { width: '240px' } });
  const league = h('select', {}, h('option', { value: '' }, 'All top-flight clubs'),
    filters.leagues.map(l => h('option', { value: l.competition_id }, `${l.name} · ${l.country || ''}`)));
  const load = async () => {
    out.classList.add('skeleton');
    const rows = await api.get('/api/clubs', { q: q.value.trim() || null, league: league.value || null, limit: 60 });
    clear(out).classList.remove('skeleton');
    out.append(table([
      { label: '#', align: 'r', render: (r, i) => i + 1 },
      { label: 'Club', render: r => h('b', {}, r.name) },
      { label: 'League', key: 'league' }, { label: 'Country', key: 'country' },
      { label: 'Valued players', align: 'r', key: 'squad_size' },
      { label: 'Avg age', align: 'r', key: 'avg_age' },
      { label: 'Squad value', align: 'r', render: r => fmt.eur(r.squad_value_eur) },
    ], rows, { onRowClick: r => { location.hash = `#/club/${r.club_id}`; } }));
  };
  q.oninput = debounce(load, 300);
  league.onchange = load;
  root.append(
    pageHead('Clubs', '45,964 clubs reconstructed from six source files. Squad value is a live GROUP BY over the players table; open a club for its finances, hierarchy and a squad "time machine".'),
    h('div', { class: 'filters' }, field('Search', q), field('League', league)),
    card(null, { engine: 'pg' }, out));
  out.append(spinner());
  await load();
}
