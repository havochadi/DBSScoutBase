// The manager's office: the club at a glance and what to do next in the transfer window.
import { api, auth } from '../api.js';
import { h, fmt, card, table, linkPlayer, rating, empty, avatar } from '../ui.js';
import { icon } from '../icons.js';
import { aiRange, STATUSES, ROLE_LABEL, demoLogin, addToShortlist, statusPill, verdictChip } from '../recruit.js';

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

  // four numbers that matter in a window; the rest lives on the squad audit
  const active = shortlist.targets.filter(t => !['signed', 'rejected'].includes(t.status));
  const negotiating = shortlist.targets.filter(t => t.status === 'negotiating').length;
  root.append(h('div', { class: 'kpi-strip' },
    kpi('Squad value', fmt.eur(s.squad_value_eur), `AI fair value ${fmt.eur(s.ai_value_eur)} · avg age ${fmt.num(s.avg_age, 1)}`),
    kpi('Expiring contracts', s.expiring_12m, 'within 12 months', s.expiring_12m >= 5 ? 'warn' : ''),
    kpi('Active targets', active.length, negotiating ? `${negotiating} in negotiation` : 'none in negotiation'),
    kpi('Budget left', plan ? fmt.eur(plan.remaining_eur) : '–', plan ? plan.name : 'no transfer plan yet')));

  // needs: the three weakest positions, one line of evidence each
  const needCards = needs.slice(0, 3).map(n => h('a', { class: `need-card ${n.need_score >= 30 ? 'hot' : n.need_score >= 15 ? 'warm' : ''}`, href: `#/recruit?role=${n.role_code}` },
    h('div', { class: 'need-head' }, h('b', {}, n.label), h('span', { class: 'need-score' }, n.need_score, h('small', {}, '/100'))),
    h('div', { class: 'bar-meter' }, h('i', { style: { width: `${Math.min(100, n.need_score)}%` } })),
    h('small', { class: 'muted' }, n.best_name
      ? `Best: ${n.best_name} (${n.best_rating})${n.benchmark ? ` · league top-quarter ${n.benchmark}` : ''}`
      : 'No natural option in the squad'),
    h('span', { class: 'panel-link' }, 'Find targets', icon('arrow', 14))));
  root.append(h('section', { 'aria-labelledby': 'needs-title' },
    h('header', { class: 'section-line' }, h('div', {}, h('h2', { id: 'needs-title' }, 'Where to strengthen'),
      h('span', {}, 'need score 0–100 against a top-quarter side in your league')),
      h('a', { class: 'panel-link', href: '#/squad' }, 'Full squad audit', icon('arrow', 15))),
    h('div', { class: 'grid g3' }, needCards)));

  // best-value targets for the biggest need + pipeline
  root.append(h('div', { class: 'grid g2 office-lower' },
    card(top ? `Top ${ROLE_LABEL[top.role_code].toLowerCase()} targets` : 'Targets', {
      sub: 'recruitment_targets() for your biggest need, weighted towards value', engine: 'pg',
      right: top ? h('a', { class: 'btn sm ghost', href: `#/recruit?role=${top.role_code}` }, 'Open finder', icon('arrow', 14)) : null },
    targets.targets.length ? h('div', { class: 'target-list' }, targets.targets.slice(0, 5).map(t => h('div', { class: 'target-row' },
      avatar(t.name, t.image_url),
      h('div', { class: 'grow' }, linkPlayer(t.player_id, t.name), h('small', { class: 'block muted' }, `${t.age} · ${t.club || ''}`)),
      rating(t.rating),
      h('div', { class: 'price' }, h('b', {}, fmt.eur(t.market_value_eur)), verdictChip(t.value_verdict)),
      h('div', { class: 'target-action' }, t.pipeline_status ? statusPill(t.pipeline_status)
        : h('button', { class: 'btn sm', 'aria-label': `Add ${t.name} to shortlist`,
          onclick: () => addToShortlist(t, { role: top.role_code, onDone: () => location.reload() }) }, '+ Add'))))) : empty('No targets found.')),

    card('Recruitment pipeline', { sub: 'targets by stage (state machine in PostgreSQL)', engine: 'pg',
      right: h('a', { class: 'btn sm ghost', href: '#/shortlist' }, 'Open shortlist', icon('arrow', 14)) },
    h('div', { class: 'pipeline-flow' }, STATUSES.filter(([k]) => k !== 'rejected').map(([k, label]) => {
      const n = shortlist.targets.filter(t => t.status === k).length;
      return h('div', { class: n ? 'on' : '' }, h('b', {}, n), h('small', {}, label));
    })),
    active.length ? table([
      { label: 'Target', render: r => linkPlayer(r.player_id, r.name) },
      { label: 'Stage', render: r => statusPill(r.status) },
      { label: 'Price', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'Report', align: 'r', render: r => r.report ? `${r.report.verdict} ${r.report.overall}/10` : h('span', { class: 'muted' }, '–') },
    ], active.slice(0, 5)) : empty('Nothing on the shortlist yet.'))));

  // sell candidates + activity
  root.append(h('div', { class: 'grid g2' },
    card('Players to move on', { sub: 'selling them would help fund the window',
      right: h('a', { class: 'btn sm ghost', href: '#/squad' }, 'Squad audit', icon('arrow', 14)) },
    table([
      { label: 'Player', render: r => h('div', {}, linkPlayer(r.player_id, r.name), h('small', { class: 'block muted' }, `${r.age} · ${contractLabel(r.contract_months)}`)) },
      { label: 'Why', render: r => sellChip(r.reason) },
      { label: 'Value', align: 'r', render: r => h('b', {}, fmt.eur(r.market_value_eur)) },
    ], sells.slice(0, 5), { empty: 'No players currently need a sales review.' })),
    card('Club activity', { sub: 'MongoDB capped collection; visible to your club’s staff only', engine: 'mongo' },
      activity.length ? h('div', { class: 'feed' }, activity.slice(0, 6).map(a => h('div', { class: 'feed-row' },
        h('span', { class: `feed-dot ${String(a.action).split('-')[0]}` }),
        h('div', { class: 'grow' },
          h('span', {}, humanAction(a.action), a.details && (a.details.player || a.details.name) ? h('b', {}, ` · ${a.details.player || a.details.name}`) : null),
          h('small', { class: 'block muted' }, `${a.user || 'system'}${a.details && a.details.to && a.details.from ? ` · ${a.details.from} → ${a.details.to}` : ''}`)),
        h('small', { class: 'muted' }, fmt.ago(a.ts))))) : empty('No activity yet.'))));
}

function kpi(label, value, sub, tone = '') {
  return h('div', { class: `kpi ${tone}` }, h('small', {}, label), h('b', { title: String(value) }, value), h('span', {}, sub));
}
const SELL = [[/model thinks/, 'Overpriced', 'warn'], [/Contract ends/, 'Expiring', 'warn'], [/Ageing/, 'Value falling', ''], [/Barely used/, 'Barely used', '']];
function sellChip(reason) {
  const [, label, cls] = SELL.find(([re]) => re.test(reason || '')) || [null, reason, ''];
  return h('span', { class: `verdict ${cls}`, title: reason }, label);
}
function contractLabel(m) {
  if (m === null || m === undefined) return 'contract unknown';
  return m <= 0 ? 'contract expired' : m < 24 ? `${m} months left` : `${fmt.num(m / 12, 1)} yrs left`;
}
function humanAction(action = '') {
  const [what, verb] = action.split('-');
  return verb ? `${what[0].toUpperCase()}${what.slice(1)} ${verb}` : action;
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
