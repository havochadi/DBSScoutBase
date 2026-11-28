// The manager's office: the club at a glance and what to do next in the transfer window.
import { api, auth } from '../api.js';
import { h, fmt, card, table, tile, linkPlayer, rating, empty, avatar } from '../ui.js';
import { icon } from '../icons.js';
import { aiRange, contractText, STATUSES, ROLE_LABEL, demoLogin, addToShortlist } from '../recruit.js';

export async function render(root) {
  root.className = 'dashboard';
  if (auth.user && auth.user.club_id) return office(root);
  return welcome(root);
}


// ------------------------------------------------------------------ signed in: the office
async function office(root) {
  const club = auth.user.club_id;
  const [squad, needs, sells, shortlist, plans, activity] = await Promise.all([
    api.get('/api/club/squad', { club }), api.get('/api/club/needs', { club }), api.get('/api/club/sell-candidates', { club }),
    api.get('/api/shortlist').catch(() => ({ targets: [] })), api.get('/api/plans').catch(() => []),
    api.get('/api/activity', { limit: 40 }).then(rows => rows.filter(a => !['login', 'registered'].includes(a.action)).slice(0, 10)),
  ]);
  const top = needs[0];
  const targets = top ? await api.get('/api/recruit/targets', { role: top.role_code, limit: 6, w_value: 30, w_quality: 30, w_upgrade: 20, w_youth: 10, w_availability: 5, w_contract: 5 }) : { targets: [] };
  const s = squad.summary, c = squad.club;
  const plan = plans.find(p => p.owner_id === auth.user.user_id) || plans[0];
  const unverified = !auth.user.club_verified;

  root.append(h('header', { class: 'edition-head' },
    h('div', {}, h('small', { class: 'eyebrow' }, `${auth.user.display_name} · ${auth.user.role}`), h('h1', {}, c.name)),
    h('span', { class: 'edition-date' }, icon('calendar', 16), `${c.league_name || ''} · data as of ${fmt.date(c.data_as_of)}`)));
  if (unverified) root.append(h('div', { class: 'note warn' }, 'Your membership of this club is not verified yet: you can analyse the squad and work on your own targets, but the club’s shared shortlist and plans appear only after an admin verifies you.'));

  root.append(h('div', { class: 'grid g6', style: { margin: '16px 0' } },
    tile('Squad value', fmt.eur(s.squad_value_eur), `AI fair value ${fmt.eur(s.ai_value_eur)}`, 'pg'),
    tile('Average age', fmt.num(s.avg_age, 1), `${s.over_31} aged 31+`, 'pg'),
    tile('Contracts ≤ 12 months', s.expiring_12m, 'renew, sell or lose for free', 'pg'),
    tile('Shortlist', shortlist.targets.filter(t => !['signed', 'rejected'].includes(t.status)).length,
      `${shortlist.targets.filter(t => t.status === 'negotiating').length} in negotiation`, 'pg'),
    tile('Plan budget left', plan ? fmt.eur(plan.remaining_eur) : '–', plan ? plan.name : 'no plan yet', 'pg'),
    tile('Injured now', s.injured, `${s.loaned_out} players out on loan`, 'pg')));

  // needs
  const needCards = needs.slice(0, 4).map(n => h('a', { class: `need-card ${n.need_score >= 30 ? 'hot' : n.need_score >= 15 ? 'warm' : ''}`, href: `#/recruit?role=${n.role_code}` },
    h('div', { class: 'need-head' }, h('b', {}, n.label), h('span', { class: 'need-score' }, `Need ${n.need_score}/100`)),
    h('div', { class: 'bar-meter' }, h('i', { style: { width: `${Math.min(100, n.need_score)}%` } })),
    h('small', {}, n.best_name
      ? `Your best current option: ${n.best_name} · ${n.best_rating}`
      : 'Your squad has no natural option'),
    h('small', { class: 'muted' }, n.benchmark
      ? `Top-quarter league benchmark: ${n.benchmark}`
      : 'No league benchmark available'),
    h('span', { class: 'panel-link' }, 'Find targets', icon('arrow', 14))));
  root.append(h('section', { 'aria-labelledby': 'needs-title' },
    h('header', { class: 'section-line' }, h('div', {}, h('h2', { id: 'needs-title' }, 'Biggest squad needs'), h('span', {}, 'Urgency score 0–100; higher means greater need, benchmarked against top-quarter clubs in your league')),
      h('a', { class: 'panel-link', href: '#/squad' }, 'Full squad audit', icon('arrow', 15))),
    h('div', { class: 'grid g4' }, needCards)));

  // best-value targets for the biggest need + pipeline
  const pipe = STATUSES.map(([k, label]) => [label, shortlist.targets.filter(t => t.status === k).length]);
  root.append(h('div', { class: 'grid g2 office-lower' },
    card(top ? `Top ${ROLE_LABEL[top.role_code].toLowerCase()} targets` : 'Targets', {
      sub: 'Recommended for your biggest squad need', engine: 'pg',
      right: top ? h('a', { class: 'btn sm ghost', href: `#/recruit?role=${top.role_code}` }, 'Open finder →') : null },

    targets.targets.length ? table([
      {
        label: 'Player',
        render: t => h('div', { class: 'row tight' },
          avatar(t.name, t.image_url),
          h('div', {},
            linkPlayer(t.player_id, t.name),
            h('small', { class: 'block muted' },
              `${t.age} · ${t.club || ''}`)
          )
        )
      },
      {
        label: 'Rating',
        align: 'c',
        render: t => rating(t.rating)
      },
      {
        label: 'Market value',
        align: 'r',
        render: t => h('b', {}, fmt.eur(t.market_value_eur))
      },
      {
        label: 'Status',
        align: 'c',
        render: t => t.pipeline_status
          ? h('span', {
              class: `stage stage-${t.pipeline_status}`
            }, t.pipeline_status)
          : h('button', {
              class: 'btn sm',
              'aria-label': `Add ${t.name} to shortlist`,
              onclick: () => addToShortlist(t, {
                role: top.role_code,
                onDone: () => location.reload()
              })
            }, '+')
      }
    ], targets.targets) : empty('No targets found.')),

    card('Recruitment pipeline', { sub: 'targets by stage (state machine in PostgreSQL)', engine: 'pg',
      right: h('a', { class: 'btn sm ghost', href: '#/shortlist' }, 'Open shortlist →') },
    h('div', { class: 'pipeline-strip' }, pipe.map(([label, n]) => h('div', {}, h('b', {}, n), h('small', {}, label)))),
    shortlist.targets.length ? table([
      { label: 'Target', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Stage', render: r => h('span', { class: `stage stage-${r.status}` }, r.status) },
      { label: 'Price', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'Max fee', align: 'r', render: r => r.max_fee_eur ? fmt.eur(r.max_fee_eur) : '–' },
      { label: 'Report', render: r => r.report ? `${r.report.verdict} ${r.report.overall}/10` : h('span', { class: 'muted' }, 'none') },
    ], shortlist.targets.filter(t => !['signed', 'rejected'].includes(t.status)).slice(0, 6)) : empty('Nothing on the shortlist yet.'))));

  // sell candidates + activity
  root.append(h('div', { class: 'grid g2', style: { marginTop: '16px' } },
    card('Potential sales', { sub: 'Players worth reviewing because of valuation, contract, age or limited playing time', engine: 'pg',
      right: h('a', { class: 'btn sm ghost', href: '#/squad' }, 'Review squad →') },
    table([
      { label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Age', align: 'r', key: 'age' },
      { label: 'Value', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'Contract', render: r => contractText(r.contract_months) },
      { label: 'Reason', render: r => h('small', { class: 'muted' }, r.reason) },
    ], sells.slice(0, 6), { empty: 'No players currently need a sales review.' })),
    card('Club activity', { sub: 'MongoDB capped collection; club entries are visible to your club’s staff only', engine: 'mongo' },
      activity.length ? h('div', { class: 'feed' }, activity.map(a => h('div', { class: 'feed-row' },
        h('span', { class: 'pill' }, a.action), h('span', {}, a.user || 'system'),
        a.details && (a.details.player || a.details.name) ? h('span', { class: 'muted' }, a.details.player || a.details.name) : null,
        a.details && a.details.to && a.details.from ? h('span', { class: 'muted' }, `${a.details.from} → ${a.details.to}`) : null,
        h('span', { class: 'spacer' }), h('small', {}, fmt.ago(a.ts))))) : empty('No activity yet.'))));
}


// ------------------------------------------------------------------ visitors
async function welcome(root) {
  const [meta, bargains] = await Promise.all([
    api.get('/api/meta'), api.get('/api/ai/mispriced', { kind: 'undervalued', min_rating: 78, max_value: 40000000, max_tier: 1, limit: 6 }),
  ]);
  const pgRows = meta.postgres.rows, docs = meta.mongodb.documents;
  root.append(
    h('section', { class: 'welcome' },
      h('div', { class: 'welcome-copy' },
        h('small', { class: 'eyebrow' }, 'Scoutbase · recruitment intelligence'),
        h('h1', {}, 'Who should we buy?'),
        h('p', {}, 'Scoutbase helps a football manager decide who to sign. It audits your squad against your own league, ranks every affordable player for the positions you need, prices each one with an AI fair-value model, and keeps the whole club’s shortlist and transfer plans in one place.'),
        h('div', { class: 'row' },
          h('button', { class: 'btn primary', onclick: () => demoLogin('manager') }, 'Try it as Newcastle United’s manager'),
          h('a', { class: 'btn', href: '#/squad?club=11' }, 'Audit any club'))),
      h('ol', { class: 'steps' }, [
        ['audit', 'Audit the squad', 'Age, contracts, minutes, fitness and value - and where you are weaker than a top-quarter side in your league.'],
        ['target', 'Find targets', 'Every player who fits the need and the budget, scored on quality, upgrade, value, age, fitness and contract - weighted your way.'],
        ['ai', 'Check the price', 'An AI model estimates what each player should cost from his profile, with an honest 80% range.'],
        ['pipeline', 'Run the pipeline', 'Shortlist, scout, negotiate, sign - a state machine the database enforces, shared with your staff.'],
        ['squads', 'Plan the window', 'Next season’s squad in a formation, with a budget in which sales pay for signings.'],
      ].map(([ico, t, d], i) => h('li', {}, h('span', { class: 'step-n' }, i + 1), icon(ico, 18), h('div', {}, h('b', {}, t), h('small', {}, d)))))),
    card('Bargains the AI model sees right now', {
      sub: 'top-flight players rated 78+ priced below the model’s 80% range, up to €40m', engine: 'pg',
      right: h('a', { class: 'btn sm ghost', href: '#/ai' }, 'How the model works →') },
    table([
      { label: 'Player', render: r => h('div', { class: 'row tight' }, avatar(r.name, r.image_url), h('div', {}, linkPlayer(r.player_id, r.name),
        h('small', { class: 'block muted' }, `${r.position} · ${r.age} · ${r.club_name || ''}`))) },
      { label: 'Rating', align: 'c', render: r => rating(r.rating) },
      { label: 'Market', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'AI fair value', align: 'r', render: r => h('b', {}, fmt.eur(r.predicted_eur)) },
      { label: '', render: r => aiRange({ low: r.low_eur, predicted: r.predicted_eur, high: r.high_eur, market: r.market_value_eur }, { compact: true }) },
    ], bargains)),
    h('details', { class: 'coverage' },
      h('summary', {}, 'Data and database design'),
      h('div', { class: 'coverage-stats' },
        stat('Player profiles', pgRows.players, '#/recruit?club=11'), stat('Transfers', pgRows.transfers, '#/squad?club=11'),
        stat('Match events', docs.events, '#/player/28003'), stat('AI valuations', pgRows.ai_valuations, '#/ai')),
      h('p', { class: 'muted' }, `${fmt.num(pgRows.market_valuations)} market valuations · ${fmt.num(pgRows.player_season_stats)} season stat lines · ${fmt.num(docs.matches)} matches with ${fmt.num(docs.events)} on-ball events`),
      table([
        { label: 'Need', key: 'need' }, { label: 'Engine', render: r => h('span', { class: `engine ${r.e}` }, r.e === 'pg' ? 'PostgreSQL' : 'MongoDB') },
        { label: 'Why it fits', key: 'why' },
      ], [
        { need: 'Transfer budget, positions, sales funding signings', e: 'pg', why: 'Triggers + row locks inside ACID transactions' },
        { need: 'Pipeline rules: who may open talks, legal moves', e: 'pg', why: 'State-machine table enforced by a trigger, append-only history' },
        { need: 'A club’s shortlist and plans stay inside the club', e: 'pg', why: 'Row-level security policies keyed on verified club membership' },
        { need: 'Needs analysis, target ranking, AI features', e: 'pg', why: 'Window functions, percentiles, LATERAL joins, a feature-engineering view' },
        { need: '~3,500 heterogeneous events per match; playing-style vectors', e: 'mongo', why: 'Schema-flexible documents, geospatial index, in-database cosine similarity' },
        { need: 'Scouting reports and the AI model registry', e: 'mongo', why: 'Nested, evolving documents with $jsonSchema validation, text index' },
      ])));
}

function stat(label, count, href) {
  return h('a', { class: 'coverage-stat', href }, h('b', {}, fmt.num(count)), label, icon('outward', 13));
}
