import { api, auth } from '../api.js';
import { h, clear, fmt, card, table, tabs, rating, avatar, linkClub, linkPlayer, spinner, empty, toast, typeahead, engine } from '../ui.js';
import { lineTime, chartBox, bars } from '../charts.js';
import { eventProfile } from './_event.js';
import { openReportEditor } from './_report.js';
import { requireLogin } from '../app.js';

export async function render(root, id) {
  const p = await api.get(`/api/players/${id}`);
  const body = h('div');
  const senior = (p.national_teams || []).find(n => n.is_senior);
  const watchBtn = h('button', { class: `btn ${p.on_watchlist ? '' : 'primary'}` }, p.on_watchlist ? '★ Watching' : '☆ Watchlist');
  watchBtn.onclick = async () => {
    if (!requireLogin('Sign in to keep a private watchlist (protected by row-level security).')) return;
    if (p.on_watchlist) { await api.del(`/api/watchlist/${id}`); p.on_watchlist = false; toast('Removed from watchlist'); }
    else { await api.post('/api/watchlist', { player_id: Number(id), priority: 2 }); p.on_watchlist = true; toast('Added to your watchlist'); }
    watchBtn.textContent = p.on_watchlist ? '★ Watching' : '☆ Watchlist';
    watchBtn.className = `btn ${p.on_watchlist ? '' : 'primary'}`;
  };
  const cmpInput = h('input', { placeholder: 'Compare with…', style: { width: '190px' } });

  root.append(
    h('div', { class: 'crumbs' }, h('a', { href: '#/players' }, 'Players'), ' / ', p.name),
    h('div', { class: 'card', style: { marginBottom: '16px' } },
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
            p.sb_player_id ? h('span', { class: 'engine mongo', title: 'Linked to StatsBomb event data by entity resolution' }, 'Event data linked') : null)),
        h('div', { class: 'facts' },
          h('div', { class: 'fact' }, h('small', {}, 'Scoutbase rating'), h('div', {}, rating(p.rating))),
          h('div', { class: 'fact' }, h('small', {}, 'Market value'), h('b', {}, fmt.eur(p.market_value_eur))),
          h('div', { class: 'fact' }, h('small', {}, 'Peak value'), h('b', {}, fmt.eur(p.peak_value_eur))),
          h('div', { class: 'fact' }, h('small', {}, `Value rank among ${{ Goalkeeper: 'goalkeepers', Defender: 'defenders', Midfield: 'midfielders', Attack: 'forwards' }[p.position_group] || 'players'}`),
            h('b', {}, p.value_rank_in_group ? `#${fmt.num(p.value_rank_in_group)}` : '–')),
          h('div', { class: 'fact' }, h('small', {}, 'Senior caps'), h('b', {}, senior ? `${senior.caps} (${senior.goals} g)` : '–'))),
      ),
      h('div', { class: 'row', style: { marginTop: '14px' } }, watchBtn,
        h('button', { class: 'btn', onclick: () => { if (requireLogin('Sign in to write scouting reports.')) openReportEditor({ player: { player_id: Number(id), name: p.name }, onSaved: () => show('reports') }); } }, '✎ Scouting report'),
        cmpInput, h('span', { class: 'spacer' }),
        h('span', { class: 'muted', style: { fontSize: '12px' } }, `Transfermarkt id ${p.player_id}${p.sb_player_id ? ` · StatsBomb id ${p.sb_player_id} (match confidence ${fmt.pct(p.sb_link_confidence)})` : ''}`))),
  );
  typeahead(cmpInput, async (q) => (await api.get('/api/search', { q })).players.map(x => ({ label: x.name, sub: x.club, value: x.player_id })),
    (it) => { location.hash = `#/compare/${id},${it.value}`; });

  const t = tabs([
    { key: 'overview', label: 'Overview' }, { key: 'career', label: 'Career' }, { key: 'transfers', label: 'Transfers' },
    { key: 'injuries', label: 'Injuries' }, { key: 'teammates', label: 'Teammates' },
    { key: 'events', label: 'Event data' }, { key: 'similar', label: 'Similar players' }, { key: 'reports', label: 'Scouting reports' },
  ], 'overview', (k) => show(k));
  root.append(t.el, body);

  async function show(key) {
    clear(body).appendChild(spinner());
    const el = await PANELS[key](id, p);
    clear(body).appendChild(el);
  }
  await show('overview');
}

const PANELS = {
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

  async transfers(id) {
    const rows = await api.get(`/api/players/${id}/transfers`);
    return card('Transfer history', { sub: 'v_transfer_feed view', engine: 'pg' }, table([
      { label: 'Date', render: r => fmt.date(r.transfer_date) }, { label: 'Season', render: r => fmt.season(r.season_start) },
      { label: 'From', render: r => linkClub(r.from_club_id, r.from_club) }, { label: 'To', render: r => linkClub(r.to_club_id, r.to_club) },
      { label: 'Type', key: 'kind' }, { label: 'Age', align: 'r', key: 'age_at_transfer' },
      { label: 'Fee', align: 'r', render: r => r.fee_eur ? fmt.eur(r.fee_eur) : (r.kind === 'Transfer' ? 'free / undisclosed' : '–') },
      { label: 'Value then', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'Fee ÷ value', align: 'r', render: r => r.fee_to_value ? `${r.fee_to_value}×` : '–' },
    ], rows));
  },

  async injuries(id) {
    const d = await api.get(`/api/players/${id}/injuries`);
    return h('div', { class: 'grid g3' },
      card('By type', { engine: 'pg' }, table([{ label: 'Injury', key: 'injury' }, { label: 'Times', align: 'r', key: 'times' },
        { label: 'Days', align: 'r', key: 'days' }], d.by_type, { empty: 'No injuries recorded.' })),
      h('div', { class: 'span2' }, card('Injury log', { engine: 'pg' }, table([
        { label: 'Injury', key: 'injury' }, { label: 'From', render: r => fmt.date(r.from_date) }, { label: 'Until', render: r => fmt.date(r.end_date) },
        { label: 'Days', align: 'r', key: 'days_missed' }, { label: 'Games', align: 'r', key: 'games_missed' }], d.injuries, { empty: 'Clean bill of health.' }))));
  },

  async teammates(id, p) {
    const rows = await api.get(`/api/players/${id}/teammates`);
    return h('div', { class: 'grid' },
      card('Most productive partnerships', { sub: 'self-referencing many-to-many (teammate_links), both directions', engine: 'pg',
        right: h('a', { class: 'btn sm', href: `#/network?from=${id}` }, 'Six degrees →') },
        table([{ label: 'Teammate', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Position', key: 'position' },
          { label: 'Club now', key: 'club' }, { label: 'Joint goals', align: 'r', key: 'joint_goal_participation' },
          { label: 'Minutes together', align: 'r', render: r => fmt.num(r.minutes_together) },
          { label: 'Points / game', align: 'r', key: 'ppg' }], rows)));
  },

  async events(id) {
    const d = await api.get(`/api/players/${id}/events`);
    return eventProfile(d, { onMatch: true });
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
