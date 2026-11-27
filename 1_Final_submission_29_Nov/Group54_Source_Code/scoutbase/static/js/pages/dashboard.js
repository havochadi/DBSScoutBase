import { api } from '../api.js';
import { h, fmt, card, table, linkPlayer, linkClub, seg, empty } from '../ui.js';
import { icon } from '../icons.js';
import { squadPitch } from '../squadpitch.js';

export async function render(root) {
  const [meta, overview, dream, risers, leaders, activity, matches] = await Promise.all([
    api.get('/api/meta'),
    api.get('/api/market/overview', { season: 2025 }),
    api.get('/api/market/dream-xi', { formation_id: 1 }),
    api.get('/api/market/momentum', { direction: 'up', limit: 8 }),
    api.get('/api/leaders', { metric: 'xg', limit: 8 }),
    api.get('/api/activity', { limit: 10 }),
    api.get('/api/matches', { competition: 'WC2022' }).catch(() => null),
  ]);
  const pgRows = meta.postgres.rows, docs = meta.mongodb.documents;

  root.className = 'dashboard';
  const lineup = h('dialog', { class: 'lineup-dialog', 'aria-labelledby': 'lineup-title' });
  const closeLineup = h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close lineup',
    onclick: () => lineup.close() }, icon('close'));
  lineup.append(h('div', { class: 'tools-head' }, h('div', {}, h('small', {}, '4–3–3'), h('h2', { id: 'lineup-title' }, 'Starting XI')), closeLineup),
    dream.length ? squadPitch(dream, { showChem: false, onSlot: sl => {
      lineup.close(); location.hash = '#/player/' + sl.player_id;
    } }) : empty('No lineup available.'),
    h('a', { class: 'panel-link', href: '#/squads', onclick: () => lineup.close() }, 'Open squad builder', icon('arrow', 15)));
  const openLineup = () => { lineup.showModal(); closeLineup.focus(); };
  const money = fmt.eur(dream.reduce((total, p) => total + Number(p.market_value_eur || 0), 0));
  const ratings = dream.filter(p => p.rating != null);
  const mean = ratings.length ? fmt.num(ratings.reduce((total, p) => total + Number(p.rating), 0) / ratings.length, 1) : '–';
  const feature = h('article', { class: 'lineup-feature' },
    h('img', { class: 'feature-photo', src: 'img/corner-flag.webp', alt: '', fetchpriority: 'high' }),
    h('div', { class: 'feature-content' },
      h('span', { class: 'formation-tag' }, icon('matches', 16), 'Formation 4–3–3'),
      h('h2', {}, 'Dream XI'),
      h('p', {}, 'The highest-rated player in each position.'),
      h('div', { class: 'feature-facts' },
        h('div', {}, h('b', {}, mean), h('small', {}, 'Average rating')),
        h('div', {}, h('b', {}, money), h('small', {}, 'Squad value'))),
      h('button', { class: 'feature-action', type: 'button', 'aria-haspopup': 'dialog', onclick: openLineup }, 'See starting XI', icon('arrow', 17))));
  root.append(h('header', { class: 'edition-head' }, h('h1', {}, 'Scouting room'),
    h('span', { class: 'edition-date' }, icon('calendar', 16), 'Data as of ' + fmt.date(meta.data_as_of))), lineup);

  const rankOut = h('div', { class: 'rank-output' });
  function showRank(key) {
    const deals = key === 'deals';
    const rows = deals ? overview.top_transfers.slice(0, 8) : risers;
    const value = r => Number(deals ? r.fee_eur : r.eur_per_month);
    const peak = Math.max(1, ...rows.map(value));
    rankOut.classList.remove('expanded');
    rankOut.replaceChildren(h('div', { class: 'rank-caption' },
      deals ? '2025/26 transfer fees' : 'Monthly value growth over the last 18 months',
      h('span', {}, deals ? 'Fee' : 'Growth / month')),
      rows.length ? h('ol', { class: 'rank-list' }, rows.map((r, i) => h('li', {},
        h('span', { class: 'rank-index' }, String(i + 1).padStart(2, '0')),
        h('div', { class: 'rank-person' }, linkPlayer(r.player_id, deals ? r.player : r.name),
          h('small', {}, deals ? [linkClub(r.from_club_id, r.from_club), ' → ', linkClub(r.to_club_id, r.to_club)] : r.club_name)),
        h('div', { class: 'rank-value' }, h('b', {}, (deals ? '' : '+') + fmt.eur(value(r))),
          h('span', { class: 'rank-track', 'aria-hidden': 'true' },
            h('i', { style: { width: Math.min(100, Math.max(0, value(r) * 100 / peak)) + '%' } })))))) : empty('No players in this ranking.'),
      rows.length > 4 ? h('button', { class: 'ranking-toggle', type: 'button', 'aria-expanded': 'false',
        onclick: e => {
          const expanded = rankOut.classList.toggle('expanded');
          e.currentTarget.textContent = expanded ? 'Show top four' : 'Show all ' + rows.length;
          e.currentTarget.setAttribute('aria-expanded', String(expanded));
        } }, 'Show all ' + rows.length) : null,
      deals ? h('small', { class: 'rank-summary' }, fmt.num(overview.kpis.paid_transfers) + ' paid transfers · ' +
        fmt.eur(overview.kpis.total_fees) + ' in fees · ' + fmt.eur(overview.kpis.median_fee) + ' median fee') : '');
  }
  showRank('deals');
  const marketCard = card('Transfer radar', { class: 'market-card', right: seg([['deals', 'Deals'], ['risers', 'Risers']], 'deals', showRank) }, rankOut,
    h('a', { class: 'panel-link', href: '#/market' }, 'Open transfer market', icon('arrow', 15)));

  const leadersCard = card('Expected goals leaders', { sub: 'all five tournaments', engine: 'mongo',
    right: h('a', { class: 'btn sm ghost', href: '#/leaders' }, 'Leaderboards →') },
    table([
      { label: 'Player', render: r => r.tm_id ? linkPlayer(r.tm_id, r.name) : h('a', { class: 'link', href: `#/sbplayer/${r._id}` }, r.name) },
      { label: 'Team', key: 'team' },
      { label: 'xG', align: 'r', render: r => fmt.num(r.value, 2) },
      { label: 'Mins', align: 'r', render: r => fmt.num(r.minutes) },
    ], leaders));

  const feed = card('Recent activity', { sub: 'Latest actions in your workspace', engine: 'mongo' },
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

  const archive = h('section', { class: 'match-archive', 'aria-labelledby': 'archive-title' },
    h('header', { class: 'section-line' },
      h('div', {}, h('h2', { id: 'archive-title' }, 'Match archive'), h('span', {}, 'World Cup 2022')),
      h('a', { href: '#/matches', class: 'panel-link' }, 'Match centre', icon('arrow', 15))));
  if (matches?.length) {
    const flags = { Argentina: '🇦🇷', Croatia: '🇭🇷', France: '🇫🇷', Morocco: '🇲🇦' };
    const team = t => h('span', { class: 'score-team' },
      h('span', { 'aria-hidden': 'true' }, flags[t.name] || ''), t.name, h('b', {}, t.score));
    archive.append(h('div', { class: 'score-strip' }, matches.slice(0, 4).map(m => h('a', { href: '#/match/' + m._id },
      h('small', {}, m.stage, m.tags?.includes('penalties') ? ' · penalties' : ''),
      team(m.home), team(m.away), h('time', { datetime: m.date }, fmt.date(m.date))))));
  } else archive.append(empty(matches ? 'No archived matches.' : 'Match results are unavailable.'));

  const metric = (label, count, href) => h('a', { class: 'coverage-stat', href }, h('b', {}, fmt.num(count)), label, icon('outward', 13));
  root.append(
    h('div', { class: 'front-page' }, feature, marketCard), archive,
    h('div', { class: 'grid g2' }, leadersCard, feed),
    h('details', { class: 'coverage' },
      h('summary', {}, 'Data coverage and database design'),
      h('div', { class: 'coverage-stats' },
        metric('Player profiles', pgRows.players, '#/players'), metric('Transfers', pgRows.transfers, '#/market'),
        metric('Match events', docs.events, '#/matches'), metric('Style profiles', docs.player_profiles, '#/leaders')),
      h('p', { class: 'muted' }, fmt.num(pgRows.market_valuations) + ' market valuations · ' +
        fmt.num(pgRows.player_season_stats) + ' season stat lines · ' + fmt.num(docs.matches) + ' matches'), split));
}
