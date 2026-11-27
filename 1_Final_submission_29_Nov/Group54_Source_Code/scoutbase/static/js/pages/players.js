import { api } from '../api.js';
import { h, clear, fmt, card, table, rating, linkClub, pageHead, spinner, avatar, field, linkPlayer, toast, seg, empty } from '../ui.js';

const defaults = { q: '', position: '', detail: '', league: '', nationality: '', min_age: '', max_age: '',
  min_value: '', max_value: '', foot: '', sort: 'value', page: 1, active: true };
const state = { ...defaults };
const compare = new Set();

export async function render(root) {
  const filters = await api.get('/api/players/filters');
  const results = h('div', { class: 'directory-results' });
  let allColumns = false;
  const columnToggle = h('button', { class: 'btn sm column-toggle', type: 'button', 'aria-pressed': 'false',
    onclick: () => {
      allColumns = !allColumns;
      results.classList.toggle('full-columns', allColumns);
      columnToggle.textContent = allColumns ? 'Fewer columns' : 'All columns';
      columnToggle.setAttribute('aria-pressed', String(allColumns));
    } }, 'All columns');
  let presentation = 'cards';
  try { if (localStorage.getItem('sb-player-view') === 'table') presentation = 'table'; } catch {}
  let pageData;
  const viewSwitch = seg([['cards', 'Cards'], ['table', 'Table']], presentation, next => {
    presentation = next;
    try { localStorage.setItem('sb-player-view', next); } catch {}
    if (pageData) paintResults();
  });
  viewSwitch.setAttribute('aria-label', 'Player directory view');
  viewSwitch.setAttribute('role', 'group');
  const compareBar = h('div', { class: 'row' });

  const inputs = new Map();
  const chips = h('div', { class: 'filter-chips', 'aria-label': 'Applied filters' });
  let request = 0, timer;
  const sortChoices = [['value', 'Most valuable'], ['rating', 'Highest rating'], ['age', 'Youngest'], ['oldest', 'Oldest'],
    ['peak', 'Highest peak value'], ['name', 'Name A–Z'], ['relevance', 'Best name match']];

  function update(key, value, delay = 0) {
    state[key] = value;
    state.page = 1;
    if (key === 'q' && (value || state.sort === 'relevance')) {
      state.sort = value ? 'relevance' : 'value';
      inputs.get('sort').el.value = state.sort;
    }
    request++;
    clearTimeout(timer);
    renderChips();
    if (delay) timer = setTimeout(load, delay);
    else load();
  }

  function control(key, label, el) {
    inputs.set(key, { label, el });
    el.value = state[key];
    const text = el.tagName === 'INPUT';
    el.addEventListener(text ? 'input' : 'change', () => {
      if (!el.checkValidity()) { el.reportValidity(); return; }
      update(key, el.value.trim(), text ? 300 : 0);
    });
    return field(label, el);
  }
  const sel = (key, options, label) => control(key, label, h('select', {},
    options.map(([v, t]) => h('option', { value: v }, t))));
  const age = (key, label) => control(key, label, h('input', { type: 'number', min: 15, max: 45, placeholder: 'Any' }));

  function resetFilters() {
    const sort = state.sort === 'relevance' ? 'value' : state.sort;
    Object.assign(state, defaults, { sort });
    for (const [key, { el }] of inputs) el.value = state[key];
    clearTimeout(timer);
    renderChips();
    inputs.get('q').el.focus();
    load();
  }
  function renderChips() {
    clear(chips);
    for (const [key, { label, el }] of inputs) {
      if (key === 'sort' || !state[key]) continue;
      const value = el.selectedOptions ? el.selectedOptions[0].textContent : el.value;
      chips.append(h('button', { type: 'button', class: 'filter-chip', 'aria-label': 'Remove ' + label + ' ' + value,
        onclick: () => { el.value = ''; update(key, ''); inputs.get('q').el.focus(); } }, label + ' · ' + value, h('span', { 'aria-hidden': 'true' }, '×')));
    }
    if (chips.childElementCount) chips.append(h('button', { class: 'clear-filters', onclick: resetFilters }, 'Clear filters'));
  }

  const toolbar = h('div', { class: 'filter-toolbar' },
    control('q', 'Player name', h('input', { type: 'search', maxlength: 60, placeholder: 'Search by name' })),
    sel('position', [['', 'Any position'], ...['Goalkeeper', 'Defender', 'Midfield', 'Attack'].map(p => [p, p])], 'Position group'),
    sel('league', [['', 'Any league'], ...filters.leagues.map(l => [l.competition_id, [l.name, l.country].filter(Boolean).join(' · ')])], 'League'),
    sel('sort', sortChoices, 'Sort by'));
  const extra = h('details', { class: 'extra-filters' },
    h('summary', {}, 'More filters'),
    h('div', { class: 'filter-fields' },
      sel('detail', [['', 'Any role'], ...filters.positions.map(p => [p.position, p.position])], 'Role'),
      sel('nationality', [['', 'Any nationality'], ...filters.nationalities.map(n => [n.country_id, n.name])], 'Nationality'),
      sel('foot', [['', 'Either foot'], ['left', 'Left'], ['right', 'Right'], ['both', 'Both']], 'Foot'),
      age('min_age', 'Min age'), age('max_age', 'Max age'),
      control('max_value', 'Max value (€)', h('input', { type: 'number', min: 0, placeholder: 'Any budget' }))));
  root.className = 'player-directory';
  const filtersPanel = h('aside', { class: 'player-filters', 'aria-label': 'Player filters', id: 'directory-filters' },
    h('h2', {}, 'Filters'), toolbar, extra, chips);
  const filterToggle = h('button', { class: 'btn filter-toggle', type: 'button', 'aria-controls': 'directory-filters',
    'aria-expanded': 'false', onclick: () => {
      const open = filtersPanel.classList.toggle('open');
      filterToggle.setAttribute('aria-expanded', String(open));
    } }, 'Filters');
  const count = h('strong', { role: 'status' });
  root.append(h('header', { class: 'directory-title' }, pageHead('Players', 'Scout by role, league and budget. Select up to four players to compare.'),
      h('img', { src: 'img/footballer.webp', alt: '' })),
    h('div', { class: 'directory-toolbar' }, count, filterToggle, viewSwitch),
    h('div', { class: 'directory-layout' }, filtersPanel, h('section', { class: 'player-listing', 'aria-label': 'Player results' }, compareBar, results)));
  renderChips();

  function renderCompareBar() {
    clear(compareBar);
    if (!compare.size) return;
    compareBar.append(h('div', { class: 'note', style: { marginBottom: '12px', width: '100%' } },
      h('div', { class: 'row' }, h('b', {}, compare.size === 1 ? 'Select one more player to compare' : `${compare.size} of 4 players selected`),
        h('span', { class: 'spacer' }),
        h('button', { class: 'btn sm', onclick: () => { compare.clear(); renderCompareBar(); if (pageData) paintResults(); } }, 'Clear'),
        compare.size > 1 ? h('a', { class: 'btn sm primary', href: `#/compare/${[...compare].join(',')}` }, 'Compare →') : null)));
  }

  function compareInput(r) {
    return h('input', { type: 'checkbox', checked: compare.has(r.player_id), 'aria-label': 'Compare ' + r.name,
      onchange: e => {
        if (!e.target.checked) compare.delete(r.player_id);
        else if (compare.size < 4) compare.add(r.player_id);
        else { e.target.checked = false; toast('You can compare up to four players.'); }
        e.target.closest('.player-pass')?.classList.toggle('chosen', e.target.checked);
        renderCompareBar();
      } });
  }

  function playerCard(r) {
    const role = (r.position_group || '').toLowerCase();
    return h('article', { class: 'player-pass' + (compare.has(r.player_id) ? ' chosen' : ''), dataset: { role } },
      h('a', { class: 'pass-profile', href: '#/player/' + r.player_id },
        h('div', { class: 'pass-portrait' },
          h('div', { class: 'pass-rating' }, h('b', {}, r.rating ?? '–'), h('span', {}, 'Rating')),
          avatar(r.name, r.image_url, true)),
        h('div', { class: 'pass-name' }, h('small', {}, r.position || r.position_group || 'Player'),
          h('h2', {}, r.name), h('span', {}, [r.club_name, r.age ? r.age + ' yrs' : null].filter(Boolean).join(' · ')))),
      h('div', { class: 'pass-foot' }, h('b', { title: 'Market value' }, fmt.eur(r.market_value_eur)),
        h('label', {}, compareInput(r), 'Compare')));
  }

  async function load() {
    results.classList.add('skeleton');
    const params = { ...state };
    const current = ++request;
    let res;
    try {
      res = await api.getFull('/api/players', params);
    } catch (err) {
      if (current !== request) return;
      pageData = null;
      count.textContent = '';
      results.classList.remove('skeleton');
      results.replaceChildren(h('p', { role: 'alert' }, err.message), h('button', { class: 'btn', onclick: load }, 'Try again'));
      return;
    }
    if (current !== request) return;
    pageData = res;
    results.classList.remove('skeleton');
    paintResults();
  }

  function paintResults() {
    const res = pageData, rows = res.data;
    count.textContent = fmt.num(res.total) + ' players';
    clear(results);
    results.append(
      presentation === 'table' ? columnToggle : '',
      presentation === 'cards' ? (rows.length ? h('div', { class: 'player-grid' }, rows.map(playerCard)) : empty('No players match these filters.')) : table([
        { label: '', render: compareInput },
        { label: 'Player', render: r => h('div', { class: 'row tight', style: { flexWrap: 'nowrap' } }, avatar(r.name, r.image_url),
          h('div', {}, linkPlayer(r.player_id, r.name), h('div', { class: 'muted', style: { fontSize: '12px' } }, r.position || r.position_group || ''))) },
        { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) },
        { label: 'Rating', align: 'c', render: r => rating(r.rating) },
        { label: 'Age', align: 'r', key: 'age' },
        { label: 'Club', render: r => linkClub(r.current_club_id, r.club_name) },
        { label: 'League', key: 'league_name' },
        { label: 'Nationality', key: 'nationality' },
        { label: 'Contract', render: r => r.contract_expires ? String(r.contract_expires).slice(0, 4) : '–' },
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
