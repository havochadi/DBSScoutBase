import { api } from '../api.js';
import { h, clear, fmt, card, table, rating, linkClub, pageHead, spinner, debounce, avatar, field } from '../ui.js';

const state = { q: '', position: '', detail: '', league: '', nationality: '', min_age: '', max_age: '',
  min_value: '', max_value: '', foot: '', sort: 'value', page: 1, active: true };
const compare = new Set();

export async function render(root) {
  const filters = await api.get('/api/players/filters');
  const results = h('div');
  const compareBar = h('div', { class: 'row' });

  const sel = (key, options, label) => {
    const el = h('select', { onchange: () => { state[key] = el.value; state.page = 1; load(); } },
      options.map(([v, t]) => h('option', { value: v, selected: String(state[key]) === String(v) }, t)));
    return field(label, el);
  };
  const num = (key, label, placeholder, width = '96px') => {
    const el = h('input', { type: 'number', value: state[key], placeholder, style: { width },
      oninput: debounce(() => { state[key] = el.value; state.page = 1; load(); }, 400) });
    return field(label, el);
  };
  const qInput = h('input', { type: 'search', value: state.q, placeholder: 'Name (fuzzy)', style: { width: '200px' },
    oninput: debounce(() => { state.q = qInput.value.trim(); state.page = 1; if (state.q) state.sort = 'relevance'; load(); }, 300) });

  root.append(
    pageHead('Players', 'Search 92,671 Transfermarkt profiles. Every filter becomes a parameter in ONE SQL query over the v_player_card view; the total count comes from a window function (count(*) OVER ()) in the same pass.'),
    h('div', { class: 'filters' },
      field('Search', qInput),
      sel('position', [['', 'Any position'], ['Goalkeeper', 'Goalkeeper'], ['Defender', 'Defender'], ['Midfield', 'Midfield'], ['Attack', 'Attack']], 'Position group'),
      sel('detail', [['', 'Any role'], ...filters.positions.map(p => [p.position, `${p.position} (${fmt.num(p.players)})`])], 'Role'),
      sel('league', [['', 'Any league'], ...filters.leagues.map(l => [l.competition_id, `${l.name} · ${l.country || ''}`])], 'League'),
      sel('nationality', [['', 'Any nationality'], ...filters.nationalities.map(n => [n.country_id, n.name])], 'Nationality'),
      sel('foot', [['', 'Either foot'], ['left', 'Left'], ['right', 'Right'], ['both', 'Both']], 'Foot'),
      num('min_age', 'Min age', '16', '76px'), num('max_age', 'Max age', '40', '76px'),
      num('max_value', 'Max value (€)', 'e.g. 20000000', '140px'),
      sel('sort', [['value', 'Most valuable'], ['rating', 'Highest rating'], ['age', 'Youngest'], ['oldest', 'Oldest'],
        ['peak', 'Highest peak value'], ['name', 'Name A-Z'], ['relevance', 'Best name match']], 'Sort')),
    compareBar,
    card(null, { engine: 'pg' }, results));

  function renderCompareBar() {
    clear(compareBar);
    if (!compare.size) return;
    compareBar.append(h('div', { class: 'note', style: { marginBottom: '12px', width: '100%' } },
      h('div', { class: 'row' }, h('b', {}, `${compare.size} selected for comparison`),
        h('span', { class: 'spacer' }),
        h('button', { class: 'btn sm', onclick: () => { compare.clear(); renderCompareBar(); load(); } }, 'Clear'),
        h('a', { class: 'btn sm primary', href: `#/compare/${[...compare].join(',')}` }, 'Compare →'))));
  }

  async function load() {
    results.classList.add('skeleton');
    const params = { ...state };
    const res = await api.getFull('/api/players', params);
    clear(results).classList.remove('skeleton');
    const rows = res.data;
    results.append(
      h('div', { class: 'row', style: { marginBottom: '8px' } },
        h('b', {}, `${fmt.num(res.total)} players`), h('span', { class: 'muted' }, 'match these filters')),
      table([
        { label: '', render: r => h('input', { type: 'checkbox', checked: compare.has(r.player_id), title: 'Compare',
          onclick: (e) => { e.stopPropagation(); e.target.checked ? compare.size < 4 ? compare.add(r.player_id) : (e.target.checked = false) : compare.delete(r.player_id); renderCompareBar(); } }) },
        { label: 'Player', render: r => h('div', { class: 'row tight', style: { flexWrap: 'nowrap' } }, avatar(r.name, r.image_url),
          h('div', {}, h('b', {}, r.name), h('div', { class: 'muted', style: { fontSize: '12px' } }, r.position || r.position_group || ''))) },
        { label: 'Age', align: 'r', key: 'age' },
        { label: 'Club', render: r => linkClub(r.current_club_id, r.club_name) },
        { label: 'League', key: 'league_name' },
        { label: 'Nationality', key: 'nationality' },
        { label: 'Contract', render: r => r.contract_expires ? String(r.contract_expires).slice(0, 4) : '–' },
        { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) },
        { label: 'Rating', align: 'c', render: r => rating(r.rating) },
      ], rows, { onRowClick: r => { location.hash = `#/player/${r.player_id}`; }, empty: 'No players match these filters.' }),
      h('div', { class: 'pager' },
        h('span', { class: 'muted' }, `Page ${res.page} of ${Math.max(1, Math.ceil(res.total / res.page_size))}`),
        h('button', { class: 'btn sm', disabled: state.page <= 1, onclick: () => { state.page--; load(); } }, '← Prev'),
        h('button', { class: 'btn sm', disabled: state.page * res.page_size >= res.total, onclick: () => { state.page++; load(); } }, 'Next →')));
  }
  results.append(spinner());
  renderCompareBar();
  await load();
}
