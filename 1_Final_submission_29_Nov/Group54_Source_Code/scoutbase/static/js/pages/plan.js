// A transfer plan: the lineup on a pitch, the money (signings minus sales), whether the plan
// fixes the squad's weaknesses, and who leaves. Every change goes through the database rules.
import { api, auth } from '../api.js';
import { h, clear, fmt, card, rating, toast, modal, field, debounce, spinner, empty, linkPlayer, engine, typeahead, table } from '../ui.js';
import { squadPitch, slotEl } from '../squadpitch.js';
import { verdictChip, statusPill, contractText } from '../recruit.js';

export async function render(root, id) {
  const [detail, formations] = await Promise.all([api.get(`/api/plans/${id}`), api.get('/api/formations')]);
  let state = detail;
  let selected = null;
  const canEdit = () => auth.user && (auth.user.user_id === state.plan.owner_id || auth.user.role === 'admin');

  const head = h('div');
  const pitchArea = h('div');
  const side = h('div', { class: 'grid' });
  const lower = h('div');
  root.append(head, h('div', { class: 'builder' }, pitchArea, side), lower);

  const apply = (d, msg) => { state = d; if (msg) toast(msg); draw(); };
  const act = async (fn, msg) => {
    try { apply(await fn(), msg); } catch (e) { toast(e.message, 'err', 'Refused by the database'); }
  };

  function draw() {
    const p = state.plan;
    clear(head).append(h('div', { class: 'crumbs' }, h('a', { href: '#/plans' }, 'Transfer plans'), ' / ', p.name),
      h('div', { class: 'page-head' }, h('div', {}, h('small', { class: 'eyebrow' }, p.club), h('h1', {}, p.name),
        h('p', {}, `${p.formation} · by ${p.owner_name} · ${p.is_shared ? 'shared with club staff' : 'private'} · version ${p.version}`,
          p.notes ? h('span', { class: 'muted' }, ` — ${p.notes}`) : null)),
        h('div', { class: 'actions' }, engine('pg'), canEdit() ? h('button', { class: 'btn', onclick: settings }, '⚙ Settings') : null)),
      ...(state.violations.length ? [violationsNote()] : []));

    const starters = state.slots.filter(s => s.is_starter);
    const bench = state.slots.filter(s => !s.is_starter);
    const pick = (sl) => { selected = sl.slot_code; draw(); };
    clear(pitchArea).append(
      squadPitch(starters, { selected, onSlot: pick }),
      h('div', { class: 'legend' }, h('span', {}, h('i', { class: 'swatch own' }), 'current squad'),
        h('span', {}, h('i', { class: 'swatch new' }), 'new signing')),
      h('h3', { style: { margin: '14px 0 0' } }, 'Bench'),
      h('div', { class: 'bench' }, bench.map(sl => slotEl(sl, { selected, onSlot: pick }))));
    clear(side).append(...(selected ? slotPanel(state.slots.find(s => s.slot_code === selected)) : summaryPanel()));
    clear(lower).append(squadPanel());
  }

  function violationsNote() {
    return h('div', { class: 'note warn', style: { marginBottom: '14px' } },
      h('b', {}, `This plan is out of date in ${state.violations.length === 1 ? 'one place' : `${state.violations.length} places`}`),
      h('ul', { style: { margin: '6px 0', paddingLeft: '18px' } },
        state.violations.map(v => h('li', {}, `${v.slot_code ? v.slot_code + ': ' : ''}${v.detail}`))),
      'Players moved on after they were planned (plan_violations()); replace or remove them.');
  }

  function money() {
    const p = state.plan;
    const spentPct = p.budget_eur ? Math.max(0, Math.min(100, 100 * p.net_spend_eur / p.budget_eur)) : 0;
    return card('Money', { sub: 'net spend = signing fees − sale fees; the trigger keeps it within the budget', engine: 'pg' },
      h('div', { class: 'money' },
        h('div', {}, h('small', {}, 'Signings'), h('b', {}, fmt.eur(p.signing_spend_eur)), h('small', {}, `${p.signings} player${p.signings === 1 ? '' : 's'}`)),
        h('div', {}, h('small', {}, 'Sales'), h('b', { class: 'delta-up' }, fmt.eur(p.sales_income_eur)), h('small', {}, `${p.departures} leaving`)),
        h('div', {}, h('small', {}, 'Net spend'), h('b', {}, fmt.eur(p.net_spend_eur)), h('small', {}, `budget ${fmt.eur(p.budget_eur)}`)),
        h('div', {}, h('small', {}, 'Left to spend'), h('b', { class: p.remaining_eur < 0 ? 'delta-down' : '' }, fmt.eur(p.remaining_eur)))),
      h('div', { class: 'bar-meter', style: { margin: '10px 0 4px' }, title: 'Budget used (net)' },
        h('i', { style: { width: `${spentPct}%`, background: spentPct > 97 ? 'var(--warn)' : 'var(--brand)' } })),
      h('div', { class: 'grid g3', style: { marginTop: '10px' } },
        stat('XI rating', p.avg_rating_xi ?? '–'), stat('XI age', p.avg_age_xi ?? '–'), stat('XI value', fmt.eur(p.xi_value_eur))));
  }

  function impact() {
    return card('Does the plan fix the weak spots?', { sub: 'club_needs() today vs the best natural option in this plan', engine: 'pg' },
      table([
        { label: 'Role', render: r => h('b', {}, r.label) },
        { label: 'Need', align: 'r', render: r => h('span', { class: r.need_score >= 30 ? 'status warn' : '' }, r.need_score) },
        { label: 'Today', align: 'c', render: r => rating(r.before_best) },
        { label: 'In plan', align: 'c', render: r => rating(r.after_best) },
        { label: 'Benchmark', align: 'c', key: 'benchmark' },
        { label: '', render: r => r.after_best && r.before_best && r.after_best > r.before_best
          ? h('span', { class: 'delta-up' }, `+${r.after_best - r.before_best}${r.via_signing ? ' via signing' : ''}`)
          : (r.after_best === null || r.after_best === undefined) ? h('span', { class: 'status warn' }, 'nobody planned') : '' },
      ], state.impact.slice(0, 6)));
  }

  function summaryPanel() {
    const ev = state.event_output;
    const btn = (label, fn, kind = '') => h('button', { class: `btn ${kind}`, disabled: !canEdit(), onclick: fn }, label);
    return [
      money(), impact(),
      card('Quick actions', { sub: 'autopick_plan(): greedy seating of your current squad in PL/pgSQL', engine: 'pg' },
        h('div', { class: 'row' },
          btn('Fill gaps from squad', () => act(() => api.post(`/api/plans/${id}/autopick`, { include_bench: true }), 'Empty slots filled from the current squad'), 'primary'),
          btn('Clear lineup', () => act(() => api.post(`/api/plans/${id}/clear`), 'Lineup cleared'), 'danger')),
        h('p', { class: 'muted small' }, canEdit() ? 'Click a slot on the pitch to change who plays there.' : 'Read-only: only the plan’s owner can change it.')),
      !ev ? card('Planned XI output per 90', { engine: 'mongo' }, empty('Event data is unavailable right now (MongoDB not reachable); the plan itself is unaffected.')) :
        card('Planned XI output per 90', { sub: `${ev.covered}/${ev.of} starters have StatsBomb event data`, engine: 'mongo' },
          ev.covered ? h('div', { class: 'grid g3' },
            stat('Non-penalty xG', fmt.num(ev.per90.np_xg, 2)), stat('Expected assists', fmt.num(ev.per90.xa, 2)),
            stat('Shots', fmt.num(ev.per90.shots, 1)), stat('Progressive passes', fmt.num(ev.per90.progressive_passes, 1)),
            stat('Pressures', fmt.num(ev.per90.pressures, 1)), stat('Tackles + interceptions', fmt.num(ev.per90.tackles_won + ev.per90.interceptions, 1)))
            : empty('No planned starters with event data.')),
    ];
  }

  function stat(label, value) {
    return h('div', { class: 'tile', style: { padding: '10px 12px' } }, h('div', { class: 'label' }, label), h('div', { class: 'value', style: { fontSize: '20px' } }, value));
  }

  function slotPanel(sl) {
    const back = h('button', { class: 'btn sm ghost', onclick: () => { selected = null; draw(); } }, '← Plan summary');
    const current = sl.player_id ? card(`${sl.slot_code} · ${sl.role_label}`, { engine: 'pg', right: back },
      h('div', { class: 'row' }, h('div', {}, h('b', { style: { fontSize: '16px' } }, linkPlayer(sl.player_id, sl.name)),
        h('div', { class: 'muted' }, `${sl.position} · ${sl.club_name || ''} · ${sl.age} yrs`)),
      h('span', { class: 'spacer' }), rating(sl.rating)),
      state.violations.filter(v => v.slot_code === sl.slot_code).map(v => h('div', { class: 'note warn', style: { marginTop: '10px' } }, v.detail)),
      h('dl', { class: 'kv', style: { marginTop: '10px' } },
        h('dt', {}, 'In the plan as'), h('dd', {}, sl.source === 'signing' ? `signing for ${fmt.eur(sl.fee_eur)}` : 'current squad'),
        h('dt', {}, 'Market / AI value'), h('dd', {}, `${fmt.eur(sl.market_value_eur)} / ${fmt.eur(sl.ai_value_eur)} `, verdictChip(sl.value_verdict)),
        h('dt', {}, 'Positional fit'), h('dd', {}, sl.fit ? `${sl.fit}%` : '–'),
        h('dt', {}, 'Contract'), h('dd', {}, fmt.date(sl.contract_expires)),
        h('dt', {}, 'Fitness'), h('dd', {}, sl.currently_injured ? h('span', { class: 'status bad' }, 'injured now') : `${sl.days_missed_3y} days out in 3 years`)),
      canEdit() ? h('div', { class: 'row', style: { marginTop: '12px' } },
        h('button', { class: 'btn', onclick: () => act(() => api.del(`/api/plans/${id}/slots/${sl.slot_code}`), `${sl.name} taken out`) }, 'Take out'),
        sl.source === 'squad' ? h('button', { class: 'btn danger', onclick: () => depart(sl) }, 'Sell / loan / release') : null) : null)
      : card(`Fill ${sl.slot_code} · ${sl.role_label}`, { engine: 'pg', right: back });
    if (!canEdit()) return [current];
    const list = h('div');
    const q = h('input', { type: 'search', placeholder: 'Name filter (market)' });
    const age = h('input', { type: 'number', placeholder: 'Max age', style: { width: '90px' }, min: 16, max: 45 });
    const maxv = h('input', { type: 'number', placeholder: 'Max €m', style: { width: '90px' }, min: 1 });
    const POOLS = { squad: 'Your squad', shortlist: 'From your shortlist', market: 'Market - within the money left' };
    const load = async () => {
      list.classList.add('skeleton');
      const rows = await api.get(`/api/plans/${id}/suggest`, { slot: sl.slot_code, q: q.value.trim() || null,
        max_age: age.value || null, max_fee: maxv.value ? Math.round(maxv.value * 1e6) : null, limit: 8 });
      clear(list).classList.remove('skeleton');
      if (!rows.length) { list.append(empty('Nobody fits this slot within the money left.')); return; }
      for (const pool of ['squad', 'shortlist', 'market']) {
        const items = rows.filter(r => r.pool === pool);
        if (!items.length) continue;
        list.append(h('h4', { class: 'pool-title' }, POOLS[pool]), ...items.map(r => h('div', { class: 'cand',
          onclick: () => act(() => api.put(`/api/plans/${id}/slots/${sl.slot_code}`, { player_id: r.player_id }),
            pool === 'squad' ? `${r.name} placed` : `${r.name} signed for ${fmt.eur(r.fee_eur)}`) },
        h('span', { class: 'n' }, r.name, ' ', rating(r.rating)),
        h('span', { class: 'v' }, pool === 'squad' ? 'own player' : fmt.eur(r.fee_eur)),
        h('small', {}, `${r.position} · ${r.club || ''} · ${r.age} yrs · fit ${r.fit}%`, ' ', verdictChip(r.value_verdict), ' ', statusPill(r.pipeline_status)))));
      }
    };
    [q, age, maxv].forEach(el => { el.oninput = debounce(load, 300); });
    const picker = card(sl.player_id ? 'Replace with…' : 'Candidates', {
      sub: 'suggest_for_plan_slot(): your squad, your shortlist, then the market (LATERAL top-N per position)', engine: 'pg' },
    h('div', { class: 'row', style: { marginBottom: '10px' } }, q, age, maxv), list);
    list.append(spinner());
    load();
    const anyInput = h('input', { type: 'search', placeholder: 'Search any player…' });
    const anyWrap = typeahead(anyInput, async (term) => (await api.get('/api/search', { q: term })).players.map(r => ({
      label: r.name, sub: `${r.position || ''} · ${r.club || ''} · ${fmt.eur(r.market_value_eur)}`, value: r })),
    (it) => { anyInput.value = ''; act(() => api.put(`/api/plans/${id}/slots/${sl.slot_code}`, { player_id: it.value.player_id }), `${it.value.name} placed`); });
    const anyone = card('Anyone – the database decides', {
      sub: 'no pre-filtering: trigger t_plan_slot_rules accepts or refuses (position, availability, budget)', engine: 'pg' }, anyWrap);
    return [current, picker, anyone];
  }

  function depart(pl) {
    const kind = h('select', {}, h('option', { value: 'sell' }, 'Sell'), h('option', { value: 'loan' }, 'Loan out'),
      h('option', { value: 'release' }, 'Release (free)'));
    const fee = h('input', { type: 'number', min: 0, step: 0.5, value: pl.market_value_eur ? pl.market_value_eur / 1e6 : 0 });
    kind.onchange = () => { fee.disabled = kind.value === 'release'; if (kind.value !== 'sell') fee.value = 0; };
    modal(`${pl.name} leaves`, [
      h('div', { class: 'grid g2' }, field('How', kind), field('Fee (€m)', fee)),
      h('p', { class: 'muted' }, `Market value ${fmt.eur(pl.market_value_eur)} · AI fair value ${fmt.eur(pl.ai_value_eur)}. A sale’s fee becomes money the plan can spend; taking him out of the lineup and recording the departure happen in one transaction.`),
    ], [{ label: 'Confirm', kind: 'primary', onClick: async () => {
      apply(await api.post(`/api/plans/${id}/departures`, { player_id: pl.player_id, kind: kind.value,
        fee_eur: Math.round(Number(fee.value || 0) * 1e6) }), `${pl.name}: ${kind.value === 'sell' ? 'sale' : kind.value} recorded`);
    } }]);
  }

  function squadPanel() {
    const leaving = state.departures;
    return h('div', { class: 'grid g2', style: { marginTop: '16px' } },
      card(`Leaving (${leaving.length})`, { sub: 'plan_departures - a sale funds signings; cancelling it is refused if the signings need the money', engine: 'pg' },
        leaving.length ? table([
          { label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Pos', key: 'position' },
          { label: 'Age', align: 'r', key: 'age' }, { label: 'How', render: r => h('span', { class: 'pill' }, r.kind) },
          { label: 'Fee', align: 'r', render: r => fmt.eur(r.fee_eur) },
          { label: 'AI value', align: 'r', render: r => h('span', {}, fmt.eur(r.ai_value_eur), ' ', verdictChip(r.value_verdict)) },
          { label: '', render: r => canEdit() ? h('button', { class: 'btn sm ghost', onclick: () =>
            act(() => api.del(`/api/plans/${id}/departures/${r.player_id}`), `${r.name} stays`) }, 'Keep him') : '' },
        ], leaving) : empty('Nobody leaving yet.')),
      card(`Rest of the squad (${state.unassigned.length})`, { sub: 'club_squad() minus the planned and leaving players: keep, sell or loan', engine: 'pg' },
        state.unassigned.length ? table([
          { label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Pos', key: 'position' },
          { label: 'Age', align: 'r', key: 'age' }, { label: 'Rating', align: 'c', render: r => rating(r.rating) },
          { label: 'Contract', render: r => contractText(r.contract_months) },
          { label: 'Value', align: 'r', render: r => h('span', {}, fmt.eur(r.market_value_eur), ' ', verdictChip(r.value_verdict)) },
          { label: '', render: r => canEdit() ? h('button', { class: 'btn sm', onclick: () => depart(r) }, 'Leaves…') : '' },
        ], state.unassigned) : empty('Everyone is in the plan.')));
  }

  function settings() {
    const p = state.plan;
    const name = h('input', { value: p.name });
    const form = h('select', {}, formations.map(f => h('option', { value: f.formation_id, selected: f.formation_id === p.formation_id }, `${f.code} - ${f.name}`)));
    const budget = h('input', { type: 'number', value: Math.round(p.budget_eur / 1e6) });
    const shared = h('input', { type: 'checkbox', checked: p.is_shared });
    const notes = h('textarea', { rows: 3, maxlength: 1000 }, p.notes || '');
    modal('Plan settings', [
      field('Name', name), field('Formation', form), field('Transfer budget (€ millions, before sales)', budget),
      h('label', { class: 'row tight' }, shared, 'Shared with the club’s recruitment staff'), field('Notes', notes),
      h('div', { class: 'note' }, 'Changing formation calls change_plan_formation(), which re-seats players in one transaction using DEFERRABLE foreign keys. Saving uses optimistic locking: if the plan changed since you opened it (version ', h('b', {}, p.version), ') the update is refused.'),
      h('button', { class: 'btn danger', type: 'button', onclick: async () => {
        if (!confirm('Delete this plan? Its lineup and departures cascade.')) return;
        await api.del(`/api/plans/${id}`); toast('Plan deleted'); document.getElementById('modal-root').innerHTML = ''; location.hash = '#/plans';
      } }, 'Delete plan'),
    ], [{ label: 'Save', kind: 'primary', onClick: async () => {
      const body = { version: p.version, name: name.value.trim(), budget_eur: Math.round(Number(budget.value) * 1e6),
        is_shared: shared.checked, notes: notes.value.trim() || null };
      if (Number(form.value) !== p.formation_id) body.formation_id = Number(form.value);
      const d = await api.patch(`/api/plans/${id}`, body);
      apply(d, d.released ? `Formation changed - ${d.released} player(s) no longer fitted anywhere and were taken out` : 'Settings saved');
    } }]);
  }

  draw();
}

