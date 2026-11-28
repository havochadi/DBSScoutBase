// Transfer plans: next season's squad for a budget, shared with the club's staff.
import { api, auth, newIdempotencyKey } from '../api.js';
import { h, fmt, card, table, pageHead, field, modal, toast, rating, empty } from '../ui.js';
import { requireLogin } from '../app.js';
import { demoLogin } from '../recruit.js';

export async function render(root) {
  root.append(pageHead('Transfer plans',
    'A plan is next season’s squad as you want it: your current players and your signings in a formation, the players you will sell, and a budget in which sales pay for signings. PostgreSQL triggers enforce the budget and positions on every change.',
    h('button', { class: 'btn primary', onclick: () => newPlan() }, '+ New plan')));
  if (!auth.user) {
    root.append(h('div', { class: 'card prompt' }, h('p', {}, 'Plans are private to a club.'),
      h('button', { class: 'btn primary', onclick: () => demoLogin('manager') }, 'Sign in as Newcastle United’s manager (demo)')));
    return;
  }
  const [plans, formations] = await Promise.all([api.get('/api/plans'), api.get('/api/formations')]);

  function newPlan() {
    if (!requireLogin('Sign in as a club manager to make transfer plans.')) return;
    if (auth.user.role === 'scout') { toast('Only a manager holds transfer plans (they carry the budget). Scouts can read shared plans.', 'err'); return; }
    const name = h('input', { placeholder: 'e.g. Summer 2026 - plan A', maxlength: 60 });
    const form = h('select', {}, formations.map(f => h('option', { value: f.formation_id }, `${f.code} - ${f.name}`)));
    const budget = h('input', { type: 'number', value: 60, min: 0, max: 2000, step: 5 });
    const shared = h('input', { type: 'checkbox', checked: true });
    const start = h('input', { type: 'checkbox', checked: true });
    const key = newIdempotencyKey();
    modal(`New plan for ${auth.user.club_name}`, [
      field('Plan name', name), field('Formation', form), field('Transfer budget (€ millions, before sales)', budget),
      h('label', { class: 'row tight' }, start, 'Start from the current squad (autopick_plan() seats your players by fit and rating)'),
      h('label', { class: 'row tight' }, shared, 'Share with the club’s recruitment staff (read-only for them)'),
    ], [{ label: 'Create plan', kind: 'primary', onClick: async () => {
      const r = await api.post('/api/plans', { name: name.value.trim(), formation_id: Number(form.value),
        budget_eur: Math.round(Number(budget.value) * 1e6), is_shared: shared.checked, start_from_squad: start.checked },
      { idempotencyKey: key });
      toast(`Plan created${r.placed ? ` - ${r.placed} current players placed` : ''}`);
      location.hash = `#/plan/${r.plan_id}`;
    } }]);
  }

  root.append(card(`${plans.length} plan${plans.length === 1 ? '' : 's'}`, {
    sub: 'v_plan_overview (security_invoker): you see your own plans and the shared plans of your club', engine: 'pg' },
  plans.length ? table([
    { label: 'Plan', render: r => h('span', {}, h('b', {}, r.name),
      r.violations ? h('span', { class: 'status warn', title: 'Players have moved on since the plan was made - open it for details' }, ` ⚠ ${r.violations}`) : null) },
    { label: 'Club', key: 'club' }, { label: 'Owner', key: 'owner_name' }, { label: 'Shape', key: 'formation' },
    { label: 'Signings', align: 'r', key: 'signings' }, { label: 'Leaving', align: 'r', key: 'departures' },
    { label: 'Net spend', align: 'r', render: r => fmt.eur(r.net_spend_eur) },
    { label: 'Budget left', align: 'r', render: r => fmt.eur(r.remaining_eur) },
    { label: 'XI rating', align: 'c', render: r => rating(r.avg_rating_xi ? Math.round(r.avg_rating_xi) : null) },
    { label: 'XI age', align: 'r', key: 'avg_age_xi' },
    { label: 'Visibility', render: r => h('span', { class: 'pill' }, r.is_shared ? 'club' : 'private') },
    { label: 'Updated', render: r => fmt.ago(r.updated_at) },
  ], plans, { onRowClick: r => { location.hash = `#/plan/${r.plan_id}`; } })
    : empty(auth.user.role === 'scout' ? 'No shared plans from your manager yet.' : 'No plans yet - create your first one.')));
}
