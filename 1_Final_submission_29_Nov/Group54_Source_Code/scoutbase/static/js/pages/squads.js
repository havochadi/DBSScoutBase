import { api, auth, newIdempotencyKey } from '../api.js';
import { h, fmt, card, table, pageHead, field, modal, toast, rating, empty } from '../ui.js';
import { requireLogin } from '../app.js';

export async function render(root) {
  const [squads, formations] = await Promise.all([api.get('/api/squads'), api.get('/api/formations')]);
  const mine = squads.filter(s => auth.user && s.owner_id === auth.user.user_id);
  const others = squads.filter(s => !auth.user || s.owner_id !== auth.user.user_id);

  const newSquad = () => {
    if (!requireLogin('Sign in to build squads - each squad is owned by you and protected by row-level security.')) return;
    const name = h('input', { placeholder: 'e.g. Moneyball XI', maxlength: 60 });
    const form = h('select', {}, formations.map(f => h('option', { value: f.formation_id }, `${f.code} - ${f.name}`)));
    const budget = h('input', { type: 'number', value: 250, min: 1, max: 3000, step: 5 });
    const perClub = h('input', { type: 'number', value: 3, min: 1, max: 11 });
    const pub = h('input', { type: 'checkbox' });
    const key = newIdempotencyKey();              // a double click creates the squad once
    modal('New squad', [
      field('Squad name', name), field('Formation', form),
      h('div', { class: 'grid g2' }, field('Budget (€ millions)', budget), field('Max players per club', perClub)),
      h('label', { class: 'row tight' }, pub, 'Make it public (others can view, only you can edit)'),
      h('div', { class: 'note' }, 'The budget, the per-club limit and positional fit are enforced by a PostgreSQL trigger on every signing - the API cannot bypass them.'),
    ], [{ label: 'Create squad', kind: 'primary', onClick: async () => {
      const r = await api.post('/api/squads', { name: name.value.trim(), formation_id: Number(form.value),
        budget_eur: Math.round(Number(budget.value) * 1e6), max_per_club: Number(perClub.value), is_public: pub.checked },
        { idempotencyKey: key });
      toast('Squad created');
      location.hash = `#/squad/${r.squad_id}`;
    } }]);
  };

  const cols = [
    { label: 'Squad', render: r => h('span', {}, h('b', {}, r.name),
      r.violations ? h('span', { class: 'status warn', title: 'Players changed after signing - open the squad for details' }, ` ⚠ ${r.violations} rule${r.violations > 1 ? 's' : ''}`) : null) },
    { label: 'Owner', key: 'owner_name' },
    { label: 'Formation', key: 'formation' }, { label: 'Players', align: 'r', render: r => `${r.players}/18` },
    { label: 'Spent', align: 'r', render: r => fmt.eur(r.spent_eur) }, { label: 'Budget', align: 'r', render: r => fmt.eur(r.budget_eur) },
    { label: 'Avg rating XI', align: 'c', render: r => rating(r.avg_rating_xi ? Math.round(r.avg_rating_xi) : null) },
    { label: 'Avg age XI', align: 'r', key: 'avg_age_xi' },
    { label: 'Visibility', render: r => h('span', { class: 'pill' }, r.is_public ? 'public' : 'private') },
    { label: 'Updated', render: r => fmt.ago(r.updated_at) },
  ];
  root.append(
    pageHead('Squad builder', 'Pick a formation and a budget, then sign players slot by slot - or let the PL/pgSQL auto-picker do it. Chemistry comes from shared clubs, leagues and nationalities between neighbouring positions.',
      h('button', { class: 'btn primary', onclick: newSquad }, '+ New squad')),
    auth.user ? card('My squads', { sub: 'row-level security: you only ever see your own private squads', engine: 'pg' },
      mine.length ? table(cols, mine, { onRowClick: r => { location.hash = `#/squad/${r.squad_id}`; } }) : empty('No squads yet - create your first one.')) :
      h('div', { class: 'note' }, h('b', {}, 'Sign in '), 'to create squads. You can still browse the public squads below.'),
    h('div', { style: { height: '16px' } }),
    card('Public squads', { engine: 'pg' }, table(cols, others, { onRowClick: r => { location.hash = `#/squad/${r.squad_id}`; }, empty: 'No public squads.' })));
}
