// Squad audit: what the club has, where it is weak against its own league, and who to sell.
import { api, auth } from '../api.js';
import { h, fmt, card, table, rating, linkPlayer, typeahead, avatar } from '../ui.js';
import { scatter, bars, chartBox } from '../charts.js';
import { icon } from '../icons.js';
import { routeParams } from '../app.js';
import { verdictChip, contractText, demoLogin, ROLE_LABEL } from '../recruit.js';

export async function render(root) {
  const params = routeParams();
  const club = params.club ? Number(params.club) : (auth.user && auth.user.club_id);
  if (!club) {
    root.append(clubPrompt('Audit a squad', 'Pick any club to audit, or sign in as its manager.'));
    return;
  }
  const [squad, needs, sells, money] = await Promise.all([
    api.get('/api/club/squad', { club }), api.get('/api/club/needs', { club }), api.get('/api/club/sell-candidates', { club }),
    api.get('/api/club/finances', { club }).catch(() => null),
  ]);
  const own = auth.user && auth.user.club_id === club;
  const c = squad.club, s = squad.summary;
  const first = squad.players.filter(p => !p.loaned_out_to);

  root.append(
    h('div', { class: 'page-head' },
      h('div', {}, h('small', { class: 'eyebrow' }, own ? 'Your club' : 'Squad audit'),
        h('h1', {}, c.name), h('p', {}, `${c.league_name || 'No league'}${c.country ? ' · ' + c.country : ''} · `,
          'Every player under contract: age, contract, minutes, fitness and value.')),
      h('div', { class: 'actions' }, switchClub(), h('a', { class: 'btn primary', href: `#/recruit${own ? '' : '?club=' + club}` }, icon('target', 16), 'Find targets'))),
    h('div', { class: 'kpi-strip', style: { marginBottom: '18px' } },
      kpi('Squad value', fmt.eur(s.squad_value_eur), `AI fair value ${fmt.eur(s.ai_value_eur)} · ${s.first_team} players`),
      kpi('Average age', fmt.num(s.avg_age, 1), `${s.over_31} aged 31+ · ${fmt.num(s.avg_age_weighted, 1)} by starts`),
      kpi('Expiring contracts', s.expiring_12m, 'within 12 months', s.expiring_12m >= 5 ? 'warn' : ''),
      kpi('Injured now', s.injured, `${s.loaned_out} out on loan`)),
  );

  // ---------------------------------------------------------------- needs
  const needCard = n => h('div', { class: `need ${n.need_score >= 30 ? 'hot' : n.need_score >= 15 ? 'warm' : ''}` },
    h('div', { class: 'need-head' },
      h('b', {}, n.label), h('span', { class: 'need-score', title: 'Need score 0-100' }, n.need_score)),
    h('div', { class: 'bar-meter' }, h('i', { style: { width: `${Math.min(100, n.need_score)}%` } })),
    h('div', { class: 'need-meta' },
      n.best_name ? h('span', {}, 'Best: ', linkPlayer(n.best_player_id, n.best_name), ' ', rating(n.best_rating)) : h('span', {}, 'No natural option'),
      h('span', { class: 'muted' }, `league benchmark ${n.benchmark ?? '–'} · depth ${n.depth}`)),
    n.reasons.length ? h('p', { class: 'need-reason', title: n.reasons.join('\n') }, n.reasons[0],
      n.reasons.length > 1 ? h('span', { class: 'muted' }, ` +${n.reasons.length - 1} more`) : null) : h('p', { class: 'muted need-reason' }, 'Well covered.'),
    n.need_score >= 10 ? h('a', { class: 'panel-link', href: `#/recruit?role=${n.role_code}${own ? '' : '&club=' + club}` },
      `Find ${/^[aeiou]/i.test(ROLE_LABEL[n.role_code]) ? 'an' : 'a'} ${ROLE_LABEL[n.role_code].toLowerCase()}`, icon('arrow', 14)) : null);
  root.append(card('Where the squad is weakest', {
    sub: 'club_needs(): each role against a top-quarter side in the same league (window functions + percentile_disc)', engine: 'pg' },
  h('div', { class: 'needs' }, needs.slice(0, 5).map(needCard)),
  needs.length > 5 ? h('details', { class: 'advanced' }, h('summary', {}, `Show all ${needs.length} positions`),
    h('div', { class: 'needs' }, needs.slice(5).map(needCard))) : null));

  // ---------------------------------------------------------------- age profile + contracts
  const ageBox = chartBox(300), contractBox = chartBox(300);
  const groups = { Goalkeeper: 'Goalkeepers', Defender: 'Defenders', Midfield: 'Midfielders', Attack: 'Forwards' };
  root.append(h('div', { class: 'grid g2', style: { marginTop: '16px' } },
    card('Age profile', { sub: 'Age vs starts last season; the shaded band is a footballer’s peak (24–29). Click a dot to open the player.', engine: 'pg' }, ageBox.wrap),
    card('When contracts run out', { sub: 'Market value by contract end year: value that walks out for free if nothing is done', engine: 'pg' }, contractBox.wrap)));
  setTimeout(() => {
    scatter(ageBox.canvas, Object.entries(groups).map(([g, label]) => ({
      label, points: first.filter(p => p.position_group === g).map(p => ({
        x: p.age, y: p.starts_last, r: 4 + Math.sqrt((p.market_value_eur || 0) / 1e6) * 0.8, id: p.player_id,
        label: `${p.name} (${p.age}) · ${p.starts_last} starts · ${fmt.eur(p.market_value_eur)}`,
      })) })), { xTitle: 'Age', yTitle: 'Starts last season', band: { from: 24, to: 29, label: 'peak years' },
      onClick: (pt) => { location.hash = `#/player/${pt.id}`; } });
    const years = {};
    for (const p of first) {
      const y = p.contract_expires ? new Date(p.contract_expires).getFullYear() : 'unknown';
      years[y] = (years[y] || 0) + Number(p.market_value_eur || 0);
    }
    const labels = Object.keys(years).sort();
    bars(contractBox.canvas, labels, [{ label: 'Market value', data: labels.map(l => years[l]) }], { yFormat: fmt.eur });
  }, 0);

  // ---------------------------------------------------------------- transfer spending (GROUPING SETS)
  if (money && money.seasons.length) {
    const moneyBox = chartBox(260);
    const tot = money.total, last = money.seasons[money.seasons.length - 1];
    root.append(card('Transfer spending by season', {
      sub: 'mv_club_finances: per-season and all-time rows from one GROUPING SETS pass over 838,737 transfers; running net by window function', engine: 'pg', style: { marginTop: '16px' } },
    h('div', { class: 'money-summary' },
      moneyFact('Spent', fmt.eur(tot.spent_eur), `${fmt.num(tot.arrivals)} arrivals, all time`),
      moneyFact('Raised from sales', fmt.eur(tot.received_eur), `${fmt.num(tot.departures)} departures, all time`),
      moneyFact('Net', fmt.eur(tot.net_eur), 'all time', tot.net_eur < 0 ? 'delta-down' : 'delta-up'),
      moneyFact(`Last window (${fmt.season(last.season_start)})`, fmt.eur(last.net_eur), `spent ${fmt.eur(last.spent_eur)} · raised ${fmt.eur(last.received_eur)}`, last.net_eur < 0 ? 'delta-down' : 'delta-up')),
    moneyBox.wrap));
    setTimeout(() => bars(moneyBox.canvas, money.seasons.map(r => fmt.season(r.season_start)),
      [{ label: 'Spent', data: money.seasons.map(r => r.spent_eur) }, { label: 'Raised from sales', data: money.seasons.map(r => r.received_eur) }],
      { yFormat: fmt.eur }), 0);
  }

  // ---------------------------------------------------------------- sell candidates
  root.append(card('Sell candidates', { sub: 'Market above the AI range, expiring contracts with a fee still attached, ageing and falling, or barely used', engine: 'pg', style: { marginTop: '16px' } },
    table([
      { label: 'Player', render: r => h('div', {}, linkPlayer(r.player_id, r.name), h('small', { class: 'block muted' }, r.position)) },
      { label: 'Age', align: 'r', key: 'age' }, { label: 'Rating', align: 'c', render: r => rating(r.rating) },
      { label: 'Market', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'AI value', align: 'r', render: r => fmt.eur(r.ai_value_eur) },
      { label: 'Contract', render: r => contractText(r.contract_months) },
      { label: 'Why sell', render: r => sellChip(r.reason) },
    ], sells, { empty: 'No obvious sales.', limit: 6 })));

  // ---------------------------------------------------------------- full squad
  const byGroup = Object.entries(groups).map(([g, label]) => [label, squad.players.filter(p => p.position_group === g)]);
  root.append(card('Full squad', { sub: 'club_squad(): profile, last season (all competitions), AI valuation and flags', engine: 'pg', style: { marginTop: '16px' } },
    ...byGroup.map(([label, rows]) => h('div', { class: 'squad-group' }, h('h3', {}, label, h('small', {}, ` ${rows.length}`)), table([
      { label: 'Player', render: r => h('div', { class: 'row tight' }, avatar(r.name, r.image_url), h('div', {}, linkPlayer(r.player_id, r.name),
        h('small', { class: 'block muted' }, r.position, r.loaned_out_to ? ` · on loan at ${r.loaned_out_to}` : '', r.on_loan_from ? ` · on loan from ${r.on_loan_from}` : ''))) },
      { label: 'Age', align: 'r', key: 'age' }, { label: 'Rating', align: 'c', render: r => rating(r.rating) },
      { label: 'Role last season', render: r => h('span', { class: `pill ${r.squad_role === 'key player' ? 'brand' : ''}` }, r.squad_role) },
      { label: 'Starts / apps', align: 'r', render: r => `${r.starts_last} / ${r.apps_last}` },
      { label: 'Market', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'AI value', align: 'r', render: r => h('span', {}, fmt.eur(r.ai_value_eur), ' ', verdictChip(r.value_verdict)) },
      { label: 'Contract', render: r => contractText(r.contract_months) },
      { label: 'Flags', render: r => r.flags.length ? h('div', { class: 'chips', title: r.flags.join('\n') },
        r.flags.slice(0, 2).map(f => h('span', { class: `flag ${/sell|injur|falling/.test(f) ? 'warn' : ''}` }, f.split(':')[0].replace(/\s*\(.*\)/, ''))),
        r.flags.length > 2 ? h('span', { class: 'flag' }, `+${r.flags.length - 2}`) : null) : '' },
    ], rows)))));
}

function moneyFact(label, value, sub, cls = '') {
  return h('div', {}, h('small', {}, label), h('b', { class: cls }, value), h('span', {}, sub));
}

function kpi(label, value, sub, tone = '') {
  return h('div', { class: `kpi ${tone}` }, h('small', {}, label), h('b', { title: String(value) }, value), h('span', {}, sub));
}
const SELL = [[/model thinks/, 'Overpriced', 'warn'], [/Contract ends/, 'Expiring', 'warn'], [/Ageing/, 'Value falling', ''], [/Barely used/, 'Barely used', '']];
function sellChip(reason) {
  const [, label, cls] = SELL.find(([re]) => re.test(reason || '')) || [null, reason, ''];
  return h('span', { class: `verdict ${cls}`, title: reason }, label);
}

function switchClub() {
  const input = h('input', { placeholder: 'Audit another club…', style: { width: '210px' } });
  const wrap = typeahead(input, async (q) => (await api.get('/api/search', { q })).clubs.map(c => ({ label: c.name, sub: c.league_id || '', value: c.club_id })),
    (it) => { location.hash = `#/squad?club=${it.value}`; });
  return wrap;
}

export function clubPrompt(title, text) {
  return h('div', { class: 'card prompt' },
    h('h1', {}, title), h('p', {}, text),
    h('div', { class: 'row' },
      h('button', { class: 'btn primary', onclick: () => demoLogin('manager') }, 'Sign in as Newcastle United’s manager (demo)'),
      switchClub()));
}

