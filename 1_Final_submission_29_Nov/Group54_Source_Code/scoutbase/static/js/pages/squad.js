import { api, auth } from '../api.js';
import { h, clear, fmt, card, rating, toast, modal, field, debounce, spinner, empty, linkPlayer, engine, typeahead } from '../ui.js';
import { squadPitch, slotEl, linkLegend } from '../squadpitch.js';

export async function render(root, id) {
  const [detail, formations] = await Promise.all([api.get(`/api/squads/${id}`), api.get('/api/formations')]);
  let state = detail;
  let selected = null;
  const canEdit = () => auth.user && (auth.user.user_id === state.squad.owner_id || auth.user.role === 'admin');

  const pitchArea = h('div');
  const side = h('div', { class: 'grid' });
  const head = h('div');
  root.append(head, h('div', { class: 'builder' }, pitchArea, side));

  const apply = (d, msg) => { state = d; if (msg) toast(msg); draw(); };
  const act = async (fn, msg) => {
    try { apply(await fn(), msg); } catch (e) { toast(e.message, 'err', 'Rule violated'); }
  };

  function draw() {
    const sq = state.squad;
    clear(head).append(h('div', { class: 'crumbs' }, h('a', { href: '#/squads' }, 'Squads'), ' / ', sq.name),
      h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, sq.name),
        h('p', {}, `${sq.formation} · owned by ${sq.owner_name} · ${sq.is_public ? 'public' : 'private'} · version ${sq.version}`,
          sq.notes ? h('span', { class: 'muted' }, ` — ${sq.notes}`) : null)),
        h('div', { class: 'actions' }, engine('pg'), canEdit() ? h('button', { class: 'btn', onclick: settings }, '⚙ Settings') : null)),
      ...(state.violations.length ? [violationsNote()] : []));

    const starters = state.slots.filter(s => s.is_starter);
    const bench = state.slots.filter(s => !s.is_starter);
    clear(pitchArea).append(
      squadPitch(starters, { links: state.links, selected, onSlot: (sl) => { selected = sl.slot_code; draw(); } }),
      linkLegend(),
      h('h3', { style: { margin: '14px 0 0' } }, 'Bench'),
      h('div', { class: 'bench' }, bench.map(sl => slotEl(sl, { selected, showChem: false, onSlot: (x) => { selected = x.slot_code; draw(); } }))));
    clear(side).append(...[].concat(selected ? slotPanel(state.slots.find(s => s.slot_code === selected)) : summaryPanel()));
  }

  // Signings are checked by the trigger; a later transfer or position change can still make a
  // signed player break a rule. squad_violations() lists those - shown here, never hidden.
  function violationsNote() {
    return h('div', { class: 'note warn', style: { marginBottom: '14px' } },
      h('b', {}, `This lineup breaks ${state.violations.length === 1 ? 'a rule' : `${state.violations.length} rules`} since players changed after signing`),
      h('ul', { style: { margin: '6px 0', paddingLeft: '18px' } },
        state.violations.map(v => h('li', {}, `${v.slot_code}: ${v.detail}`))),
      'Release or replace the players concerned',
      state.violations.some(v => v.rule === 'club_limit') ? ', or raise the per-club limit in Settings.' : '.');
  }

  function summaryPanel() {
    const sq = state.squad;
    const spentPct = Math.min(100, 100 * sq.spent_eur / sq.budget_eur);
    const nat = state.mix.filter(m => m.kind === 'nationality');
    const lg = state.mix.filter(m => m.kind === 'league');
    const ev = state.event_output;
    const btn = (label, fn, kind = '') => h('button', { class: `btn ${kind}`, disabled: !canEdit(), onclick: fn }, label);
    return [
      card('Squad summary', { engine: 'pg' },
        h('div', { class: 'row', style: { justifyContent: 'space-between' } },
          h('div', {}, h('small', {}, 'Spent (price at signing)'), h('div', { class: 'hero', style: { fontSize: '34px' } }, fmt.eur(sq.spent_eur))),
          h('div', { style: { textAlign: 'right' } }, h('small', {}, 'Remaining'), h('div', { style: { fontSize: '20px', fontWeight: 650 } }, fmt.eur(sq.remaining_eur)))),
        h('div', { class: 'bar-meter', style: { margin: '8px 0 12px' }, title: 'Budget used' }, h('i', { style: { width: `${spentPct}%`, background: spentPct > 97 ? 'var(--warn)' : 'var(--brand)' } })),
        h('div', { class: 'grid g3' },
          stat('Players', `${sq.players}/18`), stat('Team chemistry', `${sq.team_chemistry}/100`),
          stat('Value today', fmt.eur(sq.squad_value_eur)),
          stat('Avg rating XI', sq.avg_rating_xi ?? '–'), stat('Avg age XI', sq.avg_age_xi ?? '–'),
          stat('Clubs', sq.distinct_clubs), stat('Injury days (3y)', fmt.num(sq.injury_days_3y))),
        h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '10px' } },
          `Budget ${fmt.eur(sq.budget_eur)} (counts what each player cost when signed) · max ${sq.max_per_club} per club · all three rules enforced by trigger t_squad_player_rules`)),
      card('Build faster', { sub: 'auto_fill_squad(): fair-share greedy in PL/pgSQL', engine: 'pg' },
        h('div', { class: 'row' },
          btn('Auto-fill XI', () => act(() => api.post(`/api/squads/${id}/autofill`, {}), 'Starting XI filled within budget'), 'primary'),
          btn('Auto-fill U21', () => act(() => api.post(`/api/squads/${id}/autofill`, { max_age: 21 }), 'Filled with under-21 players')),
          btn('Fill bench too', () => act(() => api.post(`/api/squads/${id}/autofill`, { include_bench: true }), 'Squad completed')),
          btn('Clear', () => act(() => api.post(`/api/squads/${id}/clear`), 'Lineup cleared'), 'danger')),
        !canEdit() ? h('p', { class: 'muted', style: { fontSize: '12px' } }, 'Read-only: only the owner can edit this squad.') : null),
      !ev ? card('Expected output per 90 (starting XI)', { engine: 'mongo' }, empty('Event data is unavailable right now (MongoDB not reachable); the squad itself is unaffected.')) :
      card('Expected output per 90 (starting XI)', { sub: `${ev.covered}/${ev.of} starters have StatsBomb event data`, engine: 'mongo' },
        ev.covered ? h('div', { class: 'grid g3' },
          stat('Non-penalty xG', fmt.num(ev.per90.np_xg, 2)), stat('Expected assists', fmt.num(ev.per90.xa, 2)),
          stat('Shots', fmt.num(ev.per90.shots, 1)), stat('Progressive passes', fmt.num(ev.per90.progressive_passes, 1)),
          stat('Pressures', fmt.num(ev.per90.pressures, 1)), stat('Tackles + interceptions', fmt.num(ev.per90.tackles_won + ev.per90.interceptions, 1)))
          : empty('No starters with event data yet.')),
      card('Squad mix', { engine: 'pg' },
        h('div', { class: 'grid g2' },
          h('div', {}, h('h3', { style: { marginBottom: '6px' } }, 'Nationalities'), h('div', { class: 'chips' }, nat.map(n => h('span', { class: 'pill' }, `${n.label} ×${n.n}`)))),
          h('div', {}, h('h3', { style: { marginBottom: '6px' } }, 'Leagues'), h('div', { class: 'chips' }, lg.map(n => h('span', { class: 'pill' }, `${n.label} ×${n.n}`)))))),
    ];
  }

  function stat(label, value) {
    return h('div', { class: 'tile', style: { padding: '10px 12px' } }, h('div', { class: 'label' }, label), h('div', { class: 'value', style: { fontSize: '20px' } }, value));
  }

  function slotPanel(sl) {
    const back = h('button', { class: 'btn sm ghost', onclick: () => { selected = null; draw(); } }, '← Squad summary');
    const current = sl.player_id ? card(`${sl.slot_code} · ${sl.role_label}`, { engine: 'pg', right: back },
      h('div', { class: 'row' }, h('div', {}, h('b', { style: { fontSize: '16px' } }, linkPlayer(sl.player_id, sl.name)),
        h('div', { class: 'muted' }, `${sl.position} · ${sl.club_name || ''} · ${sl.age} yrs · ${sl.nationality || ''}`)),
        h('span', { class: 'spacer' }), rating(sl.rating)),
      state.violations.filter(v => v.slot_code === sl.slot_code).map(v => h('div', { class: 'note warn', style: { marginTop: '10px' } }, v.detail)),
      h('dl', { class: 'kv', style: { marginTop: '10px' } }, h('dt', {}, 'Signed for'), h('dd', {}, fmt.eur(sl.cost_eur)),
        h('dt', {}, 'Value today'), h('dd', {}, fmt.eur(sl.market_value_eur)),
        h('dt', {}, 'Positional fit'), h('dd', {}, sl.fit ? `${sl.fit}%` : '–'),
        h('dt', {}, 'Chemistry'), h('dd', {}, sl.chemistry !== null && sl.chemistry !== undefined ? `${sl.chemistry}/10 (avg link ${sl.link_avg}/3)` : 'bench'),
        h('dt', {}, 'Availability'), h('dd', {}, sl.currently_injured ? h('span', { class: 'status bad' }, '✚ injured') : h('span', { class: 'status good' }, '✓ available'))),
      canEdit() ? h('div', { class: 'row', style: { marginTop: '12px' } },
        h('button', { class: 'btn', onclick: () => act(() => api.post(`/api/squads/${id}/captain/${sl.slot_code}`), `${sl.name} is captain`) }, '© Make captain'),
        h('button', { class: 'btn danger', onclick: () => act(() => api.del(`/api/squads/${id}/slots/${sl.slot_code}`), `${sl.name} released`) }, 'Release')) : null)
      : card(`Sign a player: ${sl.slot_code} · ${sl.role_label}`, { engine: 'pg', right: back });
    if (!canEdit()) return current;
    const list = h('div');
    const q = h('input', { type: 'search', placeholder: 'Name filter (optional)' });
    const age = h('input', { type: 'number', placeholder: 'Max age', style: { width: '90px' }, min: 16, max: 45 });
    const maxv = h('input', { type: 'number', placeholder: 'Max €m', style: { width: '90px' }, min: 1 });
    const load = async () => {
      list.classList.add('skeleton');
      const rows = await api.get(`/api/squads/${id}/suggest`, { slot: sl.slot_code, q: q.value.trim() || null,
        max_age: age.value || null, max_value: maxv.value ? Math.round(maxv.value * 1e6) : null, limit: 20 });
      clear(list).classList.remove('skeleton');
      if (!rows.length) { list.append(empty('Nobody fits the budget, club limit and position for this slot.')); return; }
      list.append(...rows.map(r => h('div', { class: 'cand', onclick: () => act(() => api.put(`/api/squads/${id}/slots/${sl.slot_code}`, { player_id: r.player_id }), `${r.name} signed`) },
        h('span', { class: 'n' }, r.name, ' ', rating(r.rating)), h('span', { class: 'v' }, fmt.eur(r.market_value_eur)),
        h('small', {}, `${r.position} · ${r.club || ''} · ${r.age} yrs · fit ${r.fit}%`))));
    };
    [q, age, maxv].forEach(el => { el.oninput = debounce(load, 300); });
    const picker = card(sl.player_id ? 'Replace with…' : 'Eligible players', {
      sub: 'suggest_for_slot(): only players who pass position, budget and club-limit rules', engine: 'pg' },
      h('div', { class: 'row', style: { marginBottom: '10px' } }, q, age, maxv), list);
    list.append(spinner());
    load();
    // any player at all: the BEFORE trigger on squad_players is the final judge (SB001 / SB002 / SB003)
    const anyInput = h('input', { type: 'search', placeholder: 'Search any player…' });
    const anyWrap = typeahead(anyInput, async (term) => (await api.get('/api/search', { q: term })).players.map(r => ({
      label: r.name, sub: `${r.position || ''} · ${r.club || ''} · ${fmt.eur(r.market_value_eur)}`, value: r })),
      (it) => { anyInput.value = ''; act(() => api.put(`/api/squads/${id}/slots/${sl.slot_code}`, { player_id: it.value.player_id }), `${it.value.name} signed`); });
    const anyone = card('Sign anyone – the database decides', {
      sub: 'no pre-filtering here: the trigger t_squad_player_rules accepts or rejects the signing', engine: 'pg' }, anyWrap);
    return [current, anyone, picker];
  }

  function settings() {
    const sq = state.squad;
    const name = h('input', { value: sq.name });
    const form = h('select', {}, formations.map(f => h('option', { value: f.formation_id, selected: f.formation_id === sq.formation_id }, `${f.code} - ${f.name}`)));
    const budget = h('input', { type: 'number', value: Math.round(sq.budget_eur / 1e6) });
    const perClub = h('input', { type: 'number', value: sq.max_per_club, min: 1, max: 11 });
    const pub = h('input', { type: 'checkbox', checked: sq.is_public });
    modal('Squad settings', [
      field('Name', name), field('Formation', form),
      h('div', { class: 'grid g2' }, field('Budget (€ millions)', budget), field('Max per club', perClub)),
      h('label', { class: 'row tight' }, pub, 'Public squad'),
      h('div', { class: 'note' }, 'Changing formation calls change_squad_formation(), which re-seats players inside one transaction using DEFERRABLE foreign keys. Saving uses optimistic locking: if someone else changed this squad (version ', h('b', {}, sq.version), ') the update is rejected.'),
      h('button', { class: 'btn danger', type: 'button', onclick: async () => {
        if (!confirm('Delete this squad? Its lineup rows cascade.')) return;
        await api.del(`/api/squads/${id}`); toast('Squad deleted'); document.getElementById('modal-root').innerHTML = ''; location.hash = '#/squads';
      } }, 'Delete squad'),
    ], [{ label: 'Save', kind: 'primary', onClick: async () => {
      const body = { version: sq.version, name: name.value.trim(), budget_eur: Math.round(Number(budget.value) * 1e6),
        max_per_club: Number(perClub.value), is_public: pub.checked };
      if (Number(form.value) !== sq.formation_id) body.formation_id = Number(form.value);
      const d = await api.patch(`/api/squads/${id}`, body);
      apply(d, d.released ? `Formation changed - ${d.released} player(s) no longer fitted and were released` : 'Settings saved');
    } }]);
  }

  draw();
}
