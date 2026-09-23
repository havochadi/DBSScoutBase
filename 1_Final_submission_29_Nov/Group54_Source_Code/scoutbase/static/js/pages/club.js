import { api } from '../api.js';
import { h, clear, fmt, card, table, rating, linkPlayer, tile, empty, avatar } from '../ui.js';
import { bars, chartBox, theme } from '../charts.js';

export async function render(root, id) {
  const d = await api.get(`/api/clubs/${id}`);
  const c = d.club;
  const squadValue = d.squad.reduce((a, r) => a + (r.market_value_eur || 0), 0);
  const avgAge = d.squad.length ? d.squad.reduce((a, r) => a + (r.age || 0), 0) / d.squad.length : null;
  root.append(
    h('div', { class: 'crumbs' }, h('a', { href: '#/clubs' }, 'Clubs'), ' / ', c.name),
    h('div', { class: 'page-head' }, avatar(c.name, c.logo_url, true),
      h('div', {}, h('h1', {}, c.name), h('p', {}, [c.league, c.country].filter(Boolean).join(' · ') || 'Club'))),
    h('div', { class: 'grid g4', style: { marginBottom: '16px' } },
      tile('Squad value', fmt.eur(squadValue), `${d.squad.length} valued players`, 'pg'),
      tile('Average age', avgAge ? fmt.num(avgAge, 1) : '–', 'current squad', 'pg'),
      tile('All-time spend', fmt.eur(d.totals?.spent_eur), `${fmt.num(d.totals?.arrivals)} arrivals`, 'pg'),
      tile('All-time net', fmt.eur(d.totals?.net_eur), 'income − spend (GROUPING SETS total row)', 'pg')));

  // finances chart: net transfer balance per season (diverging: income positive, spend negative)
  const t = theme();
  const fin = d.finances.filter(f => f.season_start >= 2005);
  const { wrap, canvas } = chartBox(260);
  const finCard = card('Transfer balance by season', { sub: 'mv_club_finances; bar = income − spend, blue = profit, red = net spend', engine: 'pg' }, wrap,
    h('div', { class: 'legend' }, h('span', {}, h('i', { style: { background: t.pg } }), 'Net income'), h('span', {}, h('i', { style: { background: t.bad } }), 'Net spend')));
  setTimeout(() => bars(canvas, fin.map(f => fmt.season(f.season_start)), [{
    label: 'Net', data: fin.map(f => f.net_eur), colors: fin.map(f => f.net_eur >= 0 ? t.pg : t.bad) }],
    { yFormat: fmt.eur, legend: false }), 0);

  const moves = card('Record signings and sales', { sub: 'UNION ALL of two ordered sub-queries', engine: 'pg' },
    table([{ label: '', render: r => h('span', { class: `pill ${r.direction === 'in' ? 'bad' : 'good'}` }, r.direction === 'in' ? 'IN' : 'OUT') },
      { label: 'Player', render: r => linkPlayer(r.player_id, r.player_name) }, { label: 'Other club', key: 'other_club' },
      { label: 'Date', render: r => fmt.date(r.transfer_date) }, { label: 'Fee', align: 'r', render: r => fmt.eur(r.fee_eur) }], d.top_moves));

  const squad = card('Current squad', { sub: 'rank() and share-of-total window functions', engine: 'pg' },
    table([{ label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Position', key: 'position' },
      { label: 'Age', align: 'r', key: 'age' }, { label: 'Nationality', key: 'nationality' },
      { label: 'Contract', render: r => r.contract_expires ? String(r.contract_expires).slice(0, 4) : '–' },
      { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'Share', align: 'r', render: r => `${r.share_pct}%` }, { label: 'Rating', align: 'c', render: r => rating(r.rating) }],
    d.squad, { empty: 'No valued players at this club.' }));

  const family = card('Club family', { sub: 'recursive CTE with the SQL-standard CYCLE clause', engine: 'pg' },
    d.family.length > 1 ? h('div', {}, d.family.map(f => h('div', { style: { paddingLeft: `${f.depth * 18}px`, padding: '4px 0 4px ' + f.depth * 18 + 'px' } },
      f.depth ? '└ ' : '', f.club_id === Number(id) ? h('b', {}, f.name) : h('a', { class: 'link', href: `#/club/${f.club_id}` }, f.name)))) :
      empty('No reserve or youth sides recorded.'));

  // time machine
  const dateIn = h('input', { type: 'date', value: '2015-06-06', min: '1990-01-01', max: '2025-09-30' });
  const tmOut = h('div');
  const runTm = async () => {
    tmOut.classList.add('skeleton');
    const rows = await api.get(`/api/clubs/${id}/squad-at`, { on: dateIn.value });
    clear(tmOut).classList.remove('skeleton');
    tmOut.append(table([{ label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Position', key: 'position' },
      { label: 'Age then', align: 'r', key: 'age_then' }, { label: 'Joined', render: r => fmt.date(r.joined) },
      { label: 'Left', render: r => r.left_on ? fmt.date(r.left_on) : 'still there' },
      { label: 'Value then', align: 'r', render: r => fmt.eur(r.value_then) }], rows, { empty: 'Nobody registered on that date.' }));
  };
  dateIn.onchange = runTm;
  const machine = card('Squad time machine', { sub: 'player_club_spells: daterange + GiST index, query during @> date', engine: 'pg' },
    h('div', { class: 'row', style: { marginBottom: '10px' } }, h('span', {}, 'Squad on'), dateIn), tmOut);

  const history = card('League history', { engine: 'pg' }, table([{ label: 'Season', render: r => fmt.season(r.season_start) },
    { label: 'Competition', key: 'competition' }, { label: 'Pos', align: 'r', key: 'rank' }, { label: 'P', align: 'r', key: 'matches' },
    { label: 'W', align: 'r', key: 'wins' }, { label: 'D', align: 'r', key: 'draws' }, { label: 'L', align: 'r', key: 'losses' },
    { label: 'GD', align: 'r', render: r => r.goals_for - r.goals_against }, { label: 'Pts', align: 'r', key: 'points' },
    { label: 'Manager', key: 'manager_name' }], d.history, { empty: 'No league tables recorded.' }));

  finCard.classList.add('span2');
  root.append(h('div', { class: 'grid g3' }, finCard, moves), h('div', { style: { height: '16px' } }),
    h('div', { class: 'grid g2' }, squad, h('div', { class: 'grid' }, machine, family)),
    h('div', { style: { height: '16px' } }), history);
  await runTm();
}
