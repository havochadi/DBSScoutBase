import { api, auth } from '../api.js';
import { h, clear, fmt, card, table, tabs, rating, avatar, linkClub, linkPlayer, spinner, empty, toast, typeahead, engine } from '../ui.js';
import { lineTime, chartBox, bars } from '../charts.js';
import { eventProfile } from './_event.js';
import { openReportEditor } from './_report.js';
import { requireLogin } from '../app.js';
import { verdictChip, aiRange, statusPill, addToShortlist, contractText, POSITION_ROLE, ROLE_LABEL } from '../recruit.js';

export async function render(root, id) {
  const p = await api.get(`/api/players/${id}`);
  const body = h('div');
  const senior = (p.national_teams || []).find(n => n.is_senior);
  // shortlist status for the signed-in user's club (row-level security decides what is visible)
  const watchBtn = p.is_own_player ? h('span', { class: 'pill brand' }, `Your player`)
    : p.target ? h('a', { class: 'btn', href: '#/shortlist', title: 'On your club’s shortlist' }, 'On shortlist: ', statusPill(p.target.status))
      : h('button', { class: 'btn primary', onclick: () => addToShortlist({ ...p, player_id: Number(id) }, { onDone: () => window.dispatchEvent(new HashChangeEvent('hashchange')) }) }, '+ Shortlist');
  const cmpInput = h('input', { placeholder: 'Compare with another player…', style: { width: '230px' } });

  root.append(
    h('div', { class: 'crumbs' }, h('a', { href: '#/recruit' }, 'Find targets'), ' / ', p.name),
    h('div', { class: 'card profile-card', style: { marginBottom: '16px' } },
      h('div', { class: 'profile-head' },
        avatar(p.name, p.image_url, true),
        h('div', {},
          h('h1', {}, p.name),
          h('div', { class: 'row', style: { marginTop: '6px' } },
            h('span', { class: 'pill' }, p.position || p.position_group || 'Unknown'),
            p.club_name ? h('span', {}, linkClub(p.current_club_id, p.club_name)) : null,
            p.league_name ? h('span', { class: 'muted' }, p.league_name) : null,
            h('span', { class: 'muted' }, `${p.age ?? '–'} yrs · ${p.nationality || '–'}`),
            p.date_of_death ? h('span', { class: 'pill bad' }, `Died ${fmt.date(p.date_of_death)}`) : null,
            p.sb_player_id ? h('span', { class: 'engine mongo tech', title: 'Linked to StatsBomb event data by entity resolution' }, 'Event data linked') : null)),
        h('div', { class: 'facts' },
          h('div', { class: 'fact' }, h('small', {}, 'Scoutbase rating'), h('div', {}, rating(p.rating))),
          h('div', { class: 'fact' }, h('small', {}, 'Market value'), h('b', {}, fmt.eur(p.market_value_eur))),
          h('div', { class: 'fact' }, h('small', {}, 'AI fair value'), h('b', {}, fmt.eur(p.ai_value_eur)), ' ', verdictChip(p.value_verdict)),
          h('div', { class: 'fact' }, h('small', {}, 'Contract'), h('b', {}, fmt.date(p.contract_expires))),
          h('div', { class: 'fact' }, h('small', {}, `Value rank among ${{ Goalkeeper: 'goalkeepers', Defender: 'defenders', Midfield: 'midfielders', Attack: 'forwards' }[p.position_group] || 'players'}`),
            h('b', {}, p.value_rank_in_group ? `#${fmt.num(p.value_rank_in_group)}` : '–')),
          h('div', { class: 'fact' }, h('small', {}, 'Senior caps'), h('b', {}, senior ? `${senior.caps} (${senior.goals} g)` : '–'))),
      ),
      h('div', { class: 'row', style: { marginTop: '14px' } }, watchBtn,
        h('button', { class: 'btn', onclick: () => { if (requireLogin('Sign in to write scouting reports.')) openReportEditor({ player: { player_id: Number(id), name: p.name }, onSaved: () => show('reports') }); } }, '✎ Scouting report'),
        cmpInput, h('span', { class: 'spacer' }),
        h('span', { class: 'muted tech', style: { fontSize: '12px' } }, `Transfermarkt id ${p.player_id}${p.sb_player_id ? ` · StatsBomb id ${p.sb_player_id} (match confidence ${fmt.pct(p.sb_link_confidence)})` : ''}`))),
  );
  typeahead(cmpInput, async (q) => (await api.get('/api/search', { q })).players.map(x => ({ label: x.name, sub: x.club, value: x.player_id })),
    (it) => { location.hash = `#/compare/${id},${it.value}`; });

  const t = tabs([
    { key: 'recruitment', label: 'Recruitment' }, { key: 'overview', label: 'Value & profile' }, { key: 'career', label: 'Career' },
    { key: 'events', label: 'Event data' }, { key: 'similar', label: 'Cheaper alternatives' }, { key: 'reports', label: 'Scouting reports' },
  ], 'recruitment', (k) => show(k));
  root.append(t.el, body);

  async function show(key) {
    clear(body).appendChild(spinner());
    const el = await PANELS[key](id, p);
    clear(body).appendChild(el);
  }
  await show('recruitment');
}

// Dressing-room references: who in the club's squad has played with him (recursive CTE over
// 852,422 teammate links, intersected with the squad; shared spells from overlapping date ranges).
async function vouchCard(id) {
  const r = await api.get(`/api/insights/links/${id}`).catch(() => null);
  if (!r) return null;
  const direct = r.links.filter(l => l.depth === 1), second = r.links.filter(l => l.depth === 2);
  return card('Who in your squad can vouch for him?', {
    sub: 'teammate_network(): a recursive CTE over 852,422 teammate links, cross-checked with $graphLookup', engine: 'both' },
  direct.length ? h('ul', { class: 'refs' }, direct.slice(0, 6).map(l => h('li', {}, linkPlayer(l.player_id, l.name),
    h('span', { class: 'muted' }, ` ${l.position}`),
    (l.shared || []).map(sc => h('small', { class: 'block muted' }, `together at ${sc.name}, ${String(sc.since).slice(0, 4)}–${String(sc.until).slice(0, 4)}`)))))
    : h('p', { class: 'muted' }, 'Nobody in your squad has played with him.'),
  direct.length > 6 ? h('p', { class: 'muted small' }, `and ${direct.length - 6} more of your players have played with him`) : null,
  second.length ? h('div', {}, h('small', { class: 'muted' }, `${second.length} more know one of his former teammates: `),
    h('div', { class: 'chips' }, second.slice(0, 12).map(l => h('span', { class: 'pill', title: `via ${l.via_name}` }, `${l.name} · via ${l.via_name}`)))) : null,
    engineCheck(r.comparison));
}

// The same question answered by both engines: recursive CTE (PostgreSQL) and $graphLookup (MongoDB).
function engineCheck(c) {
  if (!c) return null;
  if (c.mongo_error) return h('p', { class: 'engine-check tech' }, 'MongoDB $graphLookup unavailable: ', c.mongo_error);
  return h('div', { class: 'engine-check tech' },
    h('b', {}, c.agree ? '✓ Both engines agree' : '⚠ The engines disagree (MongoDB copy may be syncing)'),
    h('div', { class: 'engine-duel' },
      h('span', {}, engine('pg'), ` recursive CTE · ${c.sql.direct} direct, ${c.sql.second} second-hand · ${fmt.ms(c.sql_ms)}`),
      h('span', {}, engine('mongo'), ` $graphLookup · ${c.mongo.direct} direct, ${c.mongo.second} second-hand · ${fmt.ms(c.mongo_ms)}`)));
}

const PANELS = {
  // Should we buy him? The AI valuation and what drives it, his contract and fitness, and how he
  // compares with the club's current option in his role.
  async recruitment(id, p) {
    const role = POSITION_ROLE[p.position] || POSITION_ROLE[p.position_group];
    const [ai, needs] = await Promise.all([
      api.get(`/api/ai/players/${id}`).catch(() => null),
      auth.user && auth.user.club_id ? api.get('/api/club/needs').catch(() => null) : null,
    ]);
    const need = needs && role ? needs.find(n => n.role_code === role) : null;
    const v = ai && ai.valuation, why = ai && ai.explanation;
    const valueCard = card('AI fair value', { sub: 'gradient-boosted model; price outside the calibrated 80% range is flagged', engine: 'both',
      right: h('a', { class: 'btn sm ghost', href: '#/ai' }, 'About the model →') },
    v ? h('div', {},
      h('div', { class: 'row', style: { gap: '22px', marginBottom: '12px' } },
        h('div', {}, h('small', { class: 'muted' }, 'Market price'), h('div', { class: 'hero' }, fmt.eur(v.market_value_eur))),
        h('div', {}, h('small', { class: 'muted' }, 'AI fair value'), h('div', { class: 'hero' }, fmt.eur(v.predicted_eur))),
        h('div', {}, verdictChip(v.verdict), h('small', { class: 'block muted' }, `fair value ÷ price ×${fmt.num(v.fair_ratio, 2)}`))),
      aiRange({ low: v.low_eur, predicted: v.predicted_eur, high: v.high_eur, market: v.market_value_eur }))
      : empty('No AI valuation: only players with a current market value are scored.'));
    const driversCard = why ? card('What drives his value', {
      sub: `compared with a typical ${why.peers.position || 'player'}${why.peers.league ? ' in the ' + why.peers.league : ''} (valued ${fmt.eur(why.peer_value_eur)} by the model): the change when each group is set to that typical player’s values`,
      engine: 'pg' },
    h('div', { class: 'drivers' }, why.drivers.filter(d => Math.abs(d.effect_pct) >= 1).map(d => {
      const w = Math.min(100, Math.abs(Math.log(1 + d.effect_pct / 100)) / Math.log(4) * 100);
      return h('div', { class: 'driver' }, h('span', {}, d.group),
        h('div', { class: 'driver-track' }, h('i', { class: d.effect_pct >= 0 ? 'up' : 'down', style: { width: `${w / 2}%` } })),
        h('b', { class: d.effect_pct >= 0 ? 'delta-up' : 'delta-down' }, `${d.effect_pct >= 0 ? '+' : ''}${fmt.num(d.effect_pct, 0)}%`));
    })), h('p', { class: 'muted small' }, 'One group at a time, so the effects overlap rather than add up. These are associations the model learned from the market, not causes (players who play a lot also get injured more). Computed live from the saved model.')) : null;
    const fit = card('Fit for your squad', { sub: need ? `club_needs(): your ${ROLE_LABEL[role].toLowerCase()} options` : 'sign in as club staff to compare with your squad', engine: 'pg' },
      need ? h('dl', { class: 'kv' },
        h('dt', {}, 'Role'), h('dd', {}, ROLE_LABEL[role]),
        h('dt', {}, 'Your best there'), h('dd', {}, need.best_name ? [linkPlayer(need.best_player_id, need.best_name), ' ', rating(need.best_rating)] : 'nobody'),
        h('dt', {}, 'Him'), h('dd', {}, rating(p.rating), need.best_rating ? h('span', { class: p.rating > need.best_rating ? 'delta-up' : 'delta-down' },
          `  ${p.rating > need.best_rating ? '+' : ''}${p.rating - need.best_rating} vs your best`) : null),
        h('dt', {}, 'League benchmark'), h('dd', {}, need.benchmark ?? '–'),
        h('dt', {}, 'Need score'), h('dd', {}, `${need.need_score}/100`, need.reasons.length ? h('small', { class: 'block muted' }, need.reasons.join('; ')) : null))
        : empty(p.is_own_player ? 'He already plays for your club.' : 'Sign in as club staff to see how he would fit.'),
      need && !p.is_own_player ? h('a', { class: 'panel-link', href: `#/recruit?role=${role}` }, `Compare with other ${ROLE_LABEL[role].toLowerCase()} targets`, '→') : null);
    const deal = card('Deal factors', { engine: 'pg' }, h('dl', { class: 'kv' },
      h('dt', {}, 'Age'), h('dd', {}, `${p.age} ${p.age <= 23 ? '(resale value ahead)' : p.age >= 30 ? '(little resale value)' : '(peak years)'}`),
      h('dt', {}, 'Contract'), h('dd', {}, fmt.date(p.contract_expires), ' · ', contractText(ai && ai.features && ai.features.contract_months !== null ? Math.round(ai.features.contract_months) : null)),
      h('dt', {}, 'Fitness'), h('dd', {}, p.currently_injured ? h('span', { class: 'status bad' }, 'injured now') : 'available',
        ` · ${fmt.num(p.days_missed_3y ?? 0)} days out in 3 years`),
      h('dt', {}, 'Value trend'), h('dd', {}, p.eur_per_month === null || p.eur_per_month === undefined ? '–' :
        h('span', { class: p.eur_per_month >= 0 ? 'delta-up' : 'delta-down' }, `${p.eur_per_month >= 0 ? '+' : ''}${fmt.eur(p.eur_per_month)} per month`)),
      h('dt', {}, 'Last 2 seasons'), h('dd', {}, p.recent_apps ? `${p.recent_apps} apps · ${p.recent_goals} goals · ${p.recent_assists} assists` : '–'),
      h('dt', {}, 'Agent'), h('dd', {}, p.agent_name || '–')));
    const refs = !p.is_own_player && auth.user && auth.user.club_id ? await vouchCard(id) : null;
    return h('div', { class: 'grid g2' }, valueCard, fit, driversCard || deal, driversCard ? deal : h('div'), refs);
  },

  async overview(id, p) {
    const data = await api.get(`/api/players/${id}/values`);
    const { wrap, canvas } = chartBox(300);
    const valueCard = card('Market value history', { sub: 'LAG() and running-max window functions; ▲ = transfer', engine: 'pg' }, wrap);
    setTimeout(() => {
      const byDate = data.values.map(v => ({ x: new Date(v.valuation_date).getTime(), y: v.value_eur }));
      const markers = data.transfers.map(t => {
        const x = new Date(t.transfer_date).getTime();
        const before = data.values.filter(v => new Date(v.valuation_date).getTime() <= x).pop();
        return { x, y: before ? before.value_eur : 0, label: `${t.from_club} → ${t.to_club}${t.fee_eur ? ` (${fmt.eur(t.fee_eur)})` : ''} · ${t.kind}` };
      });
      lineTime(canvas, [{ label: 'Market value', points: byDate, fill: true }], { stepped: true, markers });
    }, 0);
    const facts = card('Profile', { engine: 'pg' }, h('dl', { class: 'kv' },
      ...[['Full name', p.full_name], ['Born', `${fmt.date(p.date_of_birth)}${p.place_of_birth ? ', ' + p.place_of_birth : ''}${p.birth_country ? ' (' + p.birth_country + ')' : ''}`],
        ['Height', p.height_cm ? `${p.height_cm} cm` : null], ['Foot', p.foot], ['Citizenship', (p.citizenships || []).map(c => c.name + (c.is_primary ? '' : ' (2nd)')).join(', ')],
        ['Joined club', fmt.date(p.joined_on)], ['Contract until', fmt.date(p.contract_expires)],
        ['On loan from', p.on_loan_from], ['Agent', p.agent_name], ['Outfitter', p.outfitter],
      ].filter(([, v]) => v).flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])));
    const ratingCard = card('How the rating is built', { sub: 'materialised view mv_player_ratings', engine: 'pg' },
      h('div', { class: 'row', style: { gap: '16px', marginBottom: '10px' } }, h('div', { class: 'hero' }, p.rating ?? '–'),
        h('div', { class: 'muted', style: { fontSize: '12px', maxWidth: '240px' } },
          '44 + 49 × log-scaled value + 6 × (form percentile − 0.5) + league tier bonus, clamped to 40-99.')),
      ...[['Value score', p.value_score, 1], ['Form percentile (position group)', p.form_pct, 1]].map(([label, v]) =>
        h('div', { class: 'pct-row' }, h('span', {}, label), h('div', { class: 'bar-meter' }, h('i', { style: { width: `${(v || 0) * 100}%` } })), h('span', { class: 'num' }, v !== null && v !== undefined ? fmt.num(v * 100) : '–'))),
      h('dl', { class: 'kv', style: { marginTop: '10px' } },
        h('dt', {}, 'League tier bonus'), h('dd', {}, p.tier_bonus ?? '–'),
        h('dt', {}, 'Last 2 seasons'), h('dd', {}, p.recent_apps ? `${p.recent_apps} apps · ${p.recent_goals} G · ${p.recent_assists} A` : '–'),
        h('dt', {}, 'G+A per appearance'), h('dd', {}, p.ga_per_app ?? '–')));
    const momentum = card('Momentum & availability', { engine: 'pg' }, h('dl', { class: 'kv' },
      h('dt', {}, 'Value trend'), h('dd', {}, p.eur_per_month === null || p.eur_per_month === undefined ? '–' :
        h('span', { class: p.eur_per_month >= 0 ? 'delta-up' : 'delta-down' }, `${p.eur_per_month >= 0 ? '+' : ''}${fmt.eur(p.eur_per_month)} per month`), p.r2 !== null && p.r2 !== undefined ? h('span', { class: 'muted' }, ` (R² ${p.r2})`) : null),
      h('dt', {}, '18-month change'), h('dd', {}, p.first_value ? `${fmt.eur(p.first_value)} → ${fmt.eur(p.last_value)}` : '–'),
      h('dt', {}, 'Injuries (3 yrs)'), h('dd', {}, `${p.injuries_3y ?? 0} · ${fmt.num(p.days_missed_3y ?? 0)} days missed`),
      h('dt', {}, 'Status'), h('dd', {}, p.currently_injured ? h('span', { class: 'status bad' }, '✚ Currently injured') : h('span', { class: 'status good' }, '✓ Available')),
      h('dt', {}, 'National teams'), h('dd', {}, (p.national_teams || []).slice(0, 3).map(n => `${n.label}: ${n.caps} caps`).join(' · ') || '–')));
    valueCard.classList.add('span2');
    return h('div', { class: 'grid g3' }, valueCard, facts, ratingCard, momentum,
      card('Data lineage', { engine: 'both' }, h('p', { class: 'muted', style: { margin: 0, fontSize: '13px' } },
        'Everything on this tab comes from PostgreSQL: the v_player_card view (7-way join), the ratings and momentum materialised views, the injury-profile view and window functions over the partitioned market_valuations table. The Event data and Scouting report tabs read MongoDB using the StatsBomb↔Transfermarkt link table.')));
  },

  async career(id) {
    const d = await api.get(`/api/players/${id}/career`);
    const totals = d.totals.filter(r => r.season_start !== null && r.kind === null);
    const { wrap, canvas } = chartBox(240);
    const seasonCard = card('Goals and assists by season', { sub: 'all competitions', engine: 'pg' }, wrap);
    const asc = [...totals].reverse().slice(-16);
    setTimeout(() => bars(canvas, asc.map(r => fmt.season(r.season_start)), [
      { label: 'Goals', data: asc.map(r => r.goals) }, { label: 'Assists', data: asc.map(r => r.assists) }]), 0);
    const grand = d.totals.find(r => r.season_start === null && r.kind === null);
    return h('div', { class: 'grid' },
      h('div', { class: 'grid g2' }, seasonCard, card('Career totals', { sub: 'GROUP BY ROLLUP(season, competition kind)', engine: 'pg' },
        grand ? h('div', { class: 'grid g4' }, [['Apps', grand.apps], ['Goals', grand.goals], ['Assists', grand.assists], ['Minutes', fmt.num(grand.minutes)]].map(([l, v]) =>
          h('div', { class: 'tile' }, h('div', { class: 'label' }, l), h('div', { class: 'value' }, v ?? '–')))) : empty('No appearances recorded.'),
        table([{ label: 'Season', render: r => fmt.season(r.season_start) }, { label: 'Type', key: 'kind' }, { label: 'Apps', align: 'r', key: 'apps' },
          { label: 'Goals', align: 'r', key: 'goals' }, { label: 'Assists', align: 'r', key: 'assists' }],
        d.totals.filter(r => r.season_start !== null && r.kind !== null).slice(0, 12)))),
      card('Season by season', { sub: 'player × club × competition (ternary relationship)', engine: 'pg' },
        table([
          { label: 'Season', render: r => fmt.season(r.season_start) }, { label: 'Club', render: r => linkClub(r.club_id, r.club) },
          { label: 'Competition', key: 'competition' }, { label: 'Apps', align: 'r', key: 'apps' }, { label: 'G', align: 'r', key: 'goals' },
          { label: 'A', align: 'r', key: 'assists' }, { label: 'Min', align: 'r', render: r => fmt.num(r.minutes) },
          { label: 'YC', align: 'r', key: 'yellow_cards' }, { label: 'RC', align: 'r', key: 'red_cards' },
        ], d.seasons)));
  },

  async events(id) {
    const d = await api.get(`/api/players/${id}/events`);
    return eventProfile(d, { onMatch: false, playerId: id });
  },

  async similar(id, p) {
    const out = h('div');
    const budget = h('input', { type: 'range', min: 1, max: 200, value: 200, style: { width: '240px' } });
    const label = h('b', {}, 'any price');
    const run = async () => {
      const max = Number(budget.value) >= 200 ? null : Number(budget.value) * 1e6;
      label.textContent = max ? `≤ ${fmt.eur(max)}` : 'any price';
      out.classList.add('skeleton');
      try {
        const r = await api.get(`/api/insights/similar/${id}`, { max_value: max, limit: 12 });
        clear(out).classList.remove('skeleton');
        out.append(table([
          { label: 'Player', render: x => linkPlayer(x.player_id, x.name) }, { label: 'Age', align: 'r', key: 'age' },
          { label: 'Position', key: 'position' }, { label: 'Club', key: 'club_name' },
          { label: 'Style match', render: x => h('div', { class: 'row tight', style: { flexWrap: 'nowrap' } },
            h('div', { class: 'bar-meter', style: { width: '90px' } }, h('i', { style: { width: `${Math.max(0, x.similarity) * 100}%` } })),
            h('span', { class: 'num' }, fmt.pct(x.similarity))) },
          { label: 'Value', align: 'r', render: x => fmt.eur(x.market_value_eur) },
          { label: 'vs. target', align: 'r', render: x => p.market_value_eur ? h('span', { class: x.market_value_eur <= p.market_value_eur ? 'delta-up' : 'delta-down' },
            `${x.market_value_eur <= p.market_value_eur ? '−' : '+'}${fmt.eur(Math.abs(p.market_value_eur - x.market_value_eur))}`) : '–' },
          { label: 'Rating', align: 'c', render: x => rating(x.rating) },
        ], r.similar, { empty: 'No similar players within this budget.' }));
      } catch (e) {
        clear(out).classList.remove('skeleton');
        out.append(empty(e.message));
      }
    };
    budget.oninput = () => { label.textContent = Number(budget.value) >= 200 ? 'any price' : `≤ ${fmt.eur(budget.value * 1e6)}`; };
    budget.onchange = run;
    await run();
    return card('Moneyball finder', { sub: 'cosine similarity of per-90 style vectors computed inside MongoDB ($zip + $reduce), then priced from PostgreSQL', engine: 'both' },
      h('div', { class: 'row', style: { marginBottom: '12px' } }, h('span', {}, 'Budget'), budget, label), out);
  },

  async reports(id, p) {
    const rows = await api.get('/api/reports', { player_id: id });
    return card('Scouting reports', { sub: 'MongoDB documents, validated by $jsonSchema', engine: 'mongo',
      right: h('a', { class: 'btn sm', href: '#/scouting' }, 'All reports →') },
      rows.length ? h('div', { class: 'grid' }, rows.map(r => h('div', { class: 'note' },
        h('div', { class: 'row' }, h('b', {}, `${r.verdict} · ${r.overall}/10`), h('span', { class: 'pill' }, r.source === 'auto-draft' ? 'auto-draft' : 'manual'),
          h('span', { class: 'muted' }, `by ${r.author.username} · ${fmt.date(r.updated_at)}`)),
        h('p', { style: { margin: '6px 0' } }, r.summary),
        h('div', { class: 'chips' }, (r.strengths || []).map(s => h('span', { class: 'pill good' }, '+ ' + s)), (r.weaknesses || []).map(s => h('span', { class: 'pill bad' }, '− ' + s)))))) :
        empty('No reports yet — be the first to write one.'));
  },
};
