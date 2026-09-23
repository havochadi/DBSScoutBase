import { api } from '../api.js';
import { h, clear, fmt, card, table, tile, seg, linkPlayer, linkClub, pageHead, rating, field, spinner } from '../ui.js';
import { lines, bars, chartBox } from '../charts.js';

const LEAGUE_NAMES = { GB1: 'Premier League', ES1: 'LaLiga', IT1: 'Serie A', L1: 'Bundesliga', FR1: 'Ligue 1', Other: 'Rest of world' };

export async function render(root) {
  const seasons = await api.get('/api/market/seasons');
  let season = 2025;
  const seasonSel = h('select', { onchange: () => { season = Number(seasonSel.value); loadSeason(); } },
    [...seasons].reverse().map(s => h('option', { value: s.season_start, selected: s.season_start === season }, fmt.season(s.season_start))));
  const seasonArea = h('div');
  root.append(
    pageHead('Transfer market', 'Aggregates, window functions, ordered-set aggregates, GROUPING SETS / CUBE and materialised views over 838,737 transfers and 901,429 valuations.',
      field('Season', seasonSel)),
    seasonArea);

  const volCard = (() => {
    const { wrap, canvas } = chartBox(220);
    setTimeout(() => bars(canvas, seasons.map(s => String(s.season_start)), [{ label: 'Total fees', data: seasons.map(s => s.total_fees) }],
      { yFormat: fmt.eur, legend: false, autoSkip: true }), 0);
    return card('Fee volume by season', { sub: 'recorded fees, all clubs', engine: 'pg' }, wrap);
  })();

  async function loadSeason() {
    clear(seasonArea).appendChild(spinner());
    const [ov, spend] = await Promise.all([api.get('/api/market/overview', { season }), api.get('/api/market/spenders', { season, order: 'spent', limit: 12 })]);
    const k = ov.kpis;
    const spendOut = h('div');
    const renderSpend = (rows) => clear(spendOut).append(table([
      { label: '#', align: 'r', key: 'rank' }, { label: 'Club', render: r => linkClub(r.club_id, r.club) }, { label: 'League', key: 'league' },
      { label: 'Spent', align: 'r', render: r => fmt.eur(r.spent_eur) }, { label: 'Received', align: 'r', render: r => fmt.eur(r.received_eur) },
      { label: 'Net', align: 'r', render: r => h('span', { class: r.net_eur >= 0 ? 'delta-up' : 'delta-down' }, fmt.eur(r.net_eur)) }], rows));
    renderSpend(spend);
    const orderSeg = seg([['spent', 'Spent'], ['received', 'Received'], ['net_spend', 'Net spend'], ['net_income', 'Net income']], 'spent',
      async (o) => renderSpend(await api.get('/api/market/spenders', { season, order: o, limit: 12 })));
    clear(seasonArea).append(
      h('div', { class: 'grid g6', style: { marginBottom: '16px' } },
        tile('Paid transfers', fmt.num(k.paid_transfers), fmt.season(season), 'pg'),
        tile('Total fees', fmt.eur(k.total_fees), 'sum(fee)', 'pg'),
        tile('Average fee', fmt.eur(k.avg_fee), 'avg() FILTER (fee > 0)', 'pg'),
        tile('Median fee', fmt.eur(k.median_fee), 'percentile_cont(0.5)', 'pg'),
        tile('Record fee', fmt.eur(k.record_fee), 'max(fee)', 'pg'),
        tile('Loans', fmt.num(k.loans), 'count(*) FILTER (kind = Loan)', 'pg')),
      h('div', { class: 'grid g2' },
        card(`Biggest deals of ${fmt.season(season)}`, { sub: 'served by a partial covering index (fee > 0)', engine: 'pg' }, table([
          { label: 'Player', render: r => linkPlayer(r.player_id, r.player) }, { label: 'From', render: r => linkClub(r.from_club_id, r.from_club) },
          { label: 'To', render: r => linkClub(r.to_club_id, r.to_club) }, { label: 'Fee', align: 'r', render: r => fmt.eur(r.fee_eur) },
          { label: 'Fee ÷ value', align: 'r', render: r => r.fee_to_value ? `${r.fee_to_value}×` : '–' }], ov.top_transfers)),
        card('Club spending', { sub: 'materialised view + rank()', engine: 'pg', right: orderSeg }, spendOut)));
  }
  await loadSeason();

  // season-independent analytics
  const [flows, curve, up, down, bargains, overpays, roi, agents, expiring] = await Promise.all([
    api.get('/api/market/flows'), api.get('/api/market/age-curve'), api.get('/api/market/momentum', { direction: 'up', limit: 10 }),
    api.get('/api/market/momentum', { direction: 'down', limit: 10 }), api.get('/api/market/deals', { kind: 'bargains', limit: 10 }),
    api.get('/api/market/deals', { kind: 'overpays', limit: 10 }), api.get('/api/market/roi', { limit: 10 }),
    api.get('/api/market/agents', { limit: 10 }), api.get('/api/market/expiring', { limit: 12 })]);

  // league-to-league matrix with CUBE totals
  const L = flows.leagues;
  const cell = (a, b) => flows.flows.find(f => f.from_league === a && f.to_league === b);
  const max = Math.max(...flows.flows.filter(f => f.from_league && f.to_league).map(f => Number(f.total_eur)));
  const matrix = h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'From ↓ / To →'), L.map(l => h('th', { class: 'r' }, LEAGUE_NAMES[l])), h('th', { class: 'r' }, 'Total out'))),
    h('tbody', {}, [...L, null].map(a => h('tr', {}, h('td', {}, h('b', {}, a ? LEAGUE_NAMES[a] : 'Total in')),
      [...L, null].map(b => {
        const c = cell(a, b);
        const v = c ? Number(c.total_eur) : 0;
        const inner = a && b;
        return h('td', { class: 'r', title: c ? `${fmt.num(c.deals)} deals` : '',
          style: inner && v ? { background: `color-mix(in srgb, var(--pg) ${Math.round(8 + 72 * v / max)}%, transparent)` } : { fontWeight: inner ? 400 : 650 } },
          c ? fmt.eur(v) : '–');
      })))));
  const flowCard = card('Where the money flows, 2020/21 - 2025/26', { sub: 'GROUP BY CUBE(from_league, to_league): the totals row/column come from the same query', engine: 'pg' },
    h('div', { class: 'table-wrap' }, matrix));

  const groups = ['Goalkeeper', 'Defender', 'Midfield', 'Attack'];
  const ages = [...new Set(curve.map(r => r.age))].sort((a, b) => a - b);
  const { wrap, canvas } = chartBox(280);
  setTimeout(() => lines(canvas, ages, groups.map(g => ({ label: g, data: ages.map(a => { const r = curve.find(x => x.position_group === g && x.age === a); return r ? r.median_value : null; }) })),
    { yFormat: fmt.eur, xTitle: 'Age' }), 0);
  const curveCard = card('Median market value by age', { sub: 'percentile_cont(0.5) WITHIN GROUP - peak value arrives at 24-27', engine: 'pg' }, wrap);

  const pl = (rows, extra) => table([{ label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Age', align: 'r', key: 'age' },
    { label: 'Club', key: 'club_name' }, { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) }, ...extra], rows);
  const momOut = h('div');
  const momTable = (rows, rising) => clear(momOut).append(pl(rows, [{ label: 'Trend / month', align: 'r',
    render: r => h('span', { class: rising ? 'delta-up' : 'delta-down' }, `${rising ? '+' : ''}${fmt.eur(r.eur_per_month)}`) },
    { label: 'R²', align: 'r', key: 'r2' }]));
  momTable(up, true);
  const momentumCard = card('Value momentum', { sub: 'regr_slope() over 18 months (materialised view)', engine: 'pg',
    right: seg([['up', 'Rising'], ['down', 'Falling']], 'up', (k) => momTable(k === 'up' ? up : down, k === 'up')) }, momOut);

  const dealTable = (rows) => table([{ label: 'Player', render: r => linkPlayer(r.player_id, r.player_name) }, { label: 'To', key: 'to_club' },
    { label: 'Season', render: r => fmt.season(r.season_start) }, { label: 'Fee', align: 'r', render: r => fmt.eur(r.fee_eur) },
    { label: 'Value then', align: 'r', render: r => fmt.eur(r.market_value_eur) }, { label: '×', align: 'r', key: 'fee_to_value' },
    { label: 'Value now', align: 'r', render: r => fmt.eur(r.value_now) }], rows);
  const dealsOut = h('div', {}, dealTable(bargains));
  const dealsCard = card('Bargains and overpays', { sub: 'fee ÷ market value at the time (since 2019, fee ≥ €10m)', engine: 'pg',
    right: seg([['b', 'Bargains'], ['o', 'Overpays']], 'b', (k) => clear(dealsOut).append(dealTable(k === 'b' ? bargains : overpays))) }, dealsOut);

  const roiCard = card('Best investments', { sub: 'value gained since signing - LATERAL top-1 valuation per transfer', engine: 'pg' },
    table([{ label: 'Player', render: r => linkPlayer(r.player_id, r.player) }, { label: 'Club', key: 'to_club' },
      { label: 'Fee', align: 'r', render: r => fmt.eur(r.fee_eur) }, { label: 'Now', align: 'r', render: r => fmt.eur(r.value_now) },
      { label: 'Gain', align: 'r', render: r => h('span', { class: 'delta-up' }, `+${fmt.eur(r.gain_eur)} (${r.gain_pct}%)`) }], roi));

  const agentCard = card('Super-agents', { sub: 'row_number() per agent + FILTER', engine: 'pg' },
    table([{ label: 'Agency', key: 'agent' }, { label: 'Clients', align: 'r', key: 'clients' },
      { label: 'Portfolio', align: 'r', render: r => fmt.eur(r.portfolio_eur) }, { label: 'Top client', key: 'top_client' }], agents));

  const expCard = card('Contracts expiring within 12 months', { sub: 'free-agent targets as of the data snapshot', engine: 'pg' },
    table([{ label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Age', align: 'r', key: 'age' },
      { label: 'Club', key: 'club_name' }, { label: 'Expires', render: r => fmt.date(r.contract_expires) },
      { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) }, { label: 'Rating', align: 'c', render: r => rating(r.rating) }], expiring));

  flowCard.classList.add('span2');
  root.append(
    h('div', { style: { height: '16px' } }),
    h('div', { class: 'grid g3' }, flowCard, volCard),
    h('div', { style: { height: '16px' } }),
    h('div', { class: 'grid g2' }, curveCard, momentumCard, dealsCard, roiCard, agentCard, expCard));
}
