import { api } from '../api.js';
import { h, fmt, card, tile, table, linkPlayer, linkClub, rating, empty } from '../ui.js';
import { squadPitch } from '../squadpitch.js';

export async function render(root) {
  const [meta, overview, dream, risers, leaders, activity] = await Promise.all([
    api.get('/api/meta'),
    api.get('/api/market/overview', { season: 2025 }),
    api.get('/api/market/dream-xi', { formation_id: 1 }),
    api.get('/api/market/momentum', { direction: 'up', limit: 8 }),
    api.get('/api/leaders', { metric: 'xg', limit: 8 }),
    api.get('/api/activity', { limit: 10 }),
  ]);
  const pgRows = meta.postgres.rows, docs = meta.mongodb.documents;

  root.append(
    h('div', { class: 'page-head' },
      h('div', {},
        h('h1', {}, 'Football scouting, powered by two databases'),
        h('p', {}, 'Transfermarkt careers, market values and transfers live in ',
          h('b', {}, 'PostgreSQL'), ' (relational, constrained, transactional). StatsBomb match events, player style profiles and scouting reports live in ',
          h('b', {}, 'MongoDB'), ' (flexible documents, aggregation, geospatial). Open ',
          h('b', {}, 'Under the hood'), ' on any page to see every query that ran.')),
      h('div', { class: 'actions' },
        h('a', { class: 'btn primary', href: '#/squads' }, 'Build a squad'),
        h('a', { class: 'btn', href: '#/matches' }, 'Match centre'))),
    h('div', { class: 'grid g6', style: { marginBottom: '16px' } },
      tile('Players', fmt.compact(pgRows.players), 'profiles with careers', 'pg'),
      tile('Transfers', fmt.compact(pgRows.transfers), 'moves since 1950', 'pg'),
      tile('Market valuations', fmt.compact(pgRows.market_valuations), 'partitioned time series', 'pg'),
      tile('Season stat lines', fmt.compact(pgRows.player_season_stats), 'player × club × competition', 'pg'),
      tile('Match events', fmt.compact(docs.events), '233 matches, 5 tournaments', 'mongo'),
      tile('Style profiles', fmt.compact(docs.player_profiles), 'per-90 vectors + percentiles', 'mongo')),
  );

  const dreamCard = card('Dream XI', { sub: 'Highest Scoutbase Rating per position (4-3-3)', engine: 'pg',
    right: h('a', { class: 'btn sm', href: '#/squads' }, 'Build your own') },
    h('div', { style: { maxWidth: '420px', margin: '0 auto' } }, squadPitch(dream.map(d => ({ ...d, is_starter: true })), { showChem: false })),
    h('p', { class: 'muted', style: { fontSize: '12px', marginBottom: 0 } },
      'One SQL query: slots grouped into arrays per role, row_number() over each role, matched by array position.'));

  const deals = card('Biggest deals of 2025/26', { engine: 'pg', right: h('a', { class: 'btn sm ghost', href: '#/market' }, 'Transfer market →') },
    table([
      { label: 'Player', render: r => linkPlayer(r.player_id, r.player) },
      { label: 'From', render: r => linkClub(r.from_club_id, r.from_club) },
      { label: 'To', render: r => linkClub(r.to_club_id, r.to_club) },
      { label: 'Fee', align: 'r', render: r => fmt.eur(r.fee_eur) },
    ], overview.top_transfers.slice(0, 8)),
    h('div', { class: 'row', style: { marginTop: '10px', gap: '18px' } },
      h('span', { class: 'muted' }, `${fmt.num(overview.kpis.paid_transfers)} paid transfers`),
      h('span', { class: 'muted' }, `${fmt.eur(overview.kpis.total_fees)} in fees`),
      h('span', { class: 'muted' }, `median ${fmt.eur(overview.kpis.median_fee)}`)));

  const risersCard = card('Rising fastest', { sub: 'least-squares value slope, last 18 months', engine: 'pg' },
    table([
      { label: 'Player', render: r => linkPlayer(r.player_id, r.name) },
      { label: 'Age', align: 'r', key: 'age' },
      { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: '/ month', align: 'r', render: r => h('span', { class: 'delta-up' }, '+' + fmt.eur(r.eur_per_month)) },
    ], risers));

  const leadersCard = card('Expected goals leaders', { sub: 'all five tournaments', engine: 'mongo',
    right: h('a', { class: 'btn sm ghost', href: '#/leaders' }, 'Leaderboards →') },
    table([
      { label: 'Player', render: r => r.tm_id ? linkPlayer(r.tm_id, r.name) : h('a', { class: 'link', href: `#/sbplayer/${r._id}` }, r.name) },
      { label: 'Team', key: 'team' },
      { label: 'xG', align: 'r', render: r => fmt.num(r.value, 2) },
      { label: 'Mins', align: 'r', render: r => fmt.num(r.minutes) },
    ], leaders));

  const feed = card('Live activity', { sub: 'capped collection (fixed-size, insertion order)', engine: 'mongo' },
    activity.length ? h('div', {}, activity.map(a => h('div', { class: 'row', style: { padding: '6px 0', borderBottom: '1px solid var(--line)' } },
      h('span', { class: 'pill' }, a.action), h('span', {}, a.user || 'system'),
      a.details && a.details.player ? h('span', { class: 'muted' }, a.details.player) : null,
      h('span', { class: 'spacer' }), h('small', {}, fmt.ago(a.ts))))) : empty('No activity yet.'));

  const split = card('Why two databases?', { engine: 'both' },
    table([
      { label: 'Need', key: 'need' }, { label: 'Engine', render: r => h('span', { class: `engine ${r.e}` }, r.e === 'pg' ? 'PostgreSQL' : 'MongoDB') },
      { label: 'Feature that makes it fit', key: 'why' },
    ], [
      { need: 'Squad rules (budget, club cap, positions)', e: 'pg', why: 'Triggers + row locks inside ACID transactions' },
      { need: 'Who owns which squad / watchlist', e: 'pg', why: 'Row-level security policies' },
      { need: 'Careers, transfers, valuations', e: 'pg', why: 'Normalised schema, FKs, window functions, partitions' },
      { need: '~3,500 heterogeneous events per match', e: 'mongo', why: 'Schema-flexible documents with $jsonSchema on common fields' },
      { need: 'Pitch-zone and shot-map queries', e: 'mongo', why: '2d geospatial index on event coordinates' },
      { need: 'Scouting reports that evolve', e: 'mongo', why: 'Embedded arrays, text index, atomic $push/$slice' },
    ]));

  deals.classList.add('span2');
  root.append(
    h('div', { class: 'grid g3' }, dreamCard, deals),
    h('div', { style: { height: '16px' } }),
    h('div', { class: 'grid g3' }, risersCard, leadersCard, feed),
    h('div', { style: { height: '16px' } }), split);
}
