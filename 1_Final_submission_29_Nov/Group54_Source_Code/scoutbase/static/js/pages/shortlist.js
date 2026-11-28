// The club's shortlist as a recruitment pipeline. The legal moves come from the database's
// state machine (pipeline_transitions) and the trigger enforces them; the board only offers
// the moves the signed-in role may make.
import { api, auth } from '../api.js';
import { h, clear, fmt, rating, linkPlayer, modal, field, toast, empty, avatar, table } from '../ui.js';
import { requireLogin } from '../app.js';
import { icon } from '../icons.js';
import { STATUSES, STATUS_LABEL, ROLE_LABEL, ROLES, verdictChip, aiRange, demoLogin } from '../recruit.js';

const RANK = { scout: 1, manager: 2, admin: 3 };
const ACTION = { scouting: 'Send scouts', shortlisted: 'Shortlist', negotiating: 'Open talks', signed: 'Deal done',
  rejected: 'Reject', identified: 'Back to identified' };

export async function render(root) {
  root.append(h('div', { class: 'page-head' },
    h('div', {}, h('small', { class: 'eyebrow' }, 'Your club'), h('h1', {}, 'Shortlist'),
      h('p', {}, 'Every player the club is tracking, from first identified to signed. Shared with your club’s verified recruitment staff (row-level security). Scouts build the list; only a manager opens negotiations and closes deals - the database enforces both.')),
    h('div', { class: 'actions' }, h('a', { class: 'btn primary', href: '#/recruit' }, icon('target', 16), 'Find targets'))));
  if (!auth.user) {
    root.append(h('div', { class: 'card prompt' }, h('p', {}, 'The shortlist is private to a club.'),
      h('button', { class: 'btn primary', onclick: () => demoLogin('manager') }, 'Sign in as Newcastle United’s manager (demo)')));
    requireLogin('Sign in to see your club’s shortlist.');
    return;
  }
  const board = h('div');
  root.append(board);

  async function load() {
    const { targets, transitions } = await api.get('/api/shortlist');
    const allowed = (from) => transitions.filter(t => t.from_status === from && RANK[auth.user.role] >= RANK[t.min_role]);
    const blocked = (from) => transitions.filter(t => t.from_status === from && RANK[auth.user.role] < RANK[t.min_role]);
    const open = targets.filter(t => !['signed', 'rejected'].includes(t.status));
    const committed = open.filter(t => t.status === 'negotiating').reduce((s, t) => s + Number(t.max_fee_eur || 0), 0);
    clear(board).append(
      h('div', { class: 'grid g4', style: { marginBottom: '16px' } },
        stat('Live targets', open.length), stat('In negotiation', open.filter(t => t.status === 'negotiating').length),
        stat('Ceiling on open talks', fmt.eur(committed)),
        stat('Below AI range', open.filter(t => t.value_verdict === 'undervalued').length)),
      targets.length ? h('div', { class: 'kanban' }, STATUSES.map(([status, label]) => {
        const items = targets.filter(t => t.status === status);
        return h('section', { class: `lane lane-${status}`, 'aria-label': label },
          h('header', {}, h('b', {}, label), h('span', { class: 'count' }, items.length)),
          items.length ? items.map(t => targetCard(t, allowed(t.status), blocked(t.status))) : h('p', { class: 'muted lane-empty' }, '–'));
      })) : empty('No targets yet. Use Find targets, or “+ Shortlist” on any player page.'));
  }

  function targetCard(t, moves, blocked) {
    const gain = t.value_when_added && t.market_value_eur ? t.market_value_eur - t.value_when_added : null;
    return h('article', { class: 'target' },
      h('div', { class: 'row tight' }, avatar(t.name, t.image_url),
        h('div', { class: 'grow' }, linkPlayer(t.player_id, t.name),
          h('small', { class: 'block muted' }, `${t.position} · ${t.age} · ${t.club_name || ''}`)),
        rating(t.rating)),
      h('div', { class: 'target-meta' },
        h('span', { class: 'pill' }, `P${t.priority}`), t.role_code ? h('span', { class: 'pill' }, ROLE_LABEL[t.role_code]) : null,
        verdictChip(t.value_verdict),
        t.report ? h('span', { class: `pill ${t.report.verdict === 'Sign' ? 'good' : ''}`, title: `${t.report.reports} report(s)` },
          `Report: ${t.report.verdict} ${t.report.overall}/10`) : h('span', { class: 'pill muted' }, 'no report yet'),
        t.currently_injured ? h('span', { class: 'status bad' }, 'injured') : null),
      aiRange({ low: t.ai_low_eur, predicted: t.ai_value_eur, high: t.ai_high_eur, market: t.market_value_eur }, { compact: true }),
      h('dl', { class: 'kv tight' },
        h('dt', {}, 'Price'), h('dd', {}, fmt.eur(t.market_value_eur), gain ? h('small', { class: gain > 0 ? 'delta-up' : 'delta-down' },
          ` ${gain > 0 ? '+' : ''}${fmt.eur(gain)} since added`) : null),
        h('dt', {}, 'Max fee'), h('dd', {}, t.max_fee_eur ? fmt.eur(t.max_fee_eur) : h('span', { class: 'muted' }, 'not set')),
        h('dt', {}, 'Contract'), h('dd', {}, fmt.date(t.contract_expires))),
      t.notes ? h('p', { class: 'target-notes' }, t.notes) : null,
      h('div', { class: 'target-actions' },
        moves.map(m => h('button', { class: `btn sm ${m.to_status === 'rejected' ? 'ghost' : ''}`, onclick: () => move(t, m.to_status) },
          ACTION[m.to_status] || STATUS_LABEL[m.to_status])),
        blocked.length ? h('span', { class: 'muted small', title: 'The pipeline_transitions table requires a manager for these moves' },
          `${blocked.map(b => STATUS_LABEL[b.to_status]).join(', ')}: manager only`) : null,
        h('span', { class: 'spacer' }),
        h('button', { class: 'icon-btn', title: 'Edit', 'aria-label': `Edit ${t.name}`, onclick: () => edit(t) }, '✎'),
        h('button', { class: 'icon-btn', title: 'History', 'aria-label': `History of ${t.name}`, onclick: () => history(t) }, icon('activity', 15))),
      h('small', { class: 'muted' }, `Added by ${t.added_by} · ${fmt.ago(t.added_at)} · moved ${fmt.ago(t.status_changed_at)}`));
  }

  async function move(t, to) {
    if (to === 'negotiating' && !t.max_fee_eur) {
      edit(t, 'Set the maximum fee before opening negotiations (a CHECK constraint requires it).', to);
      return;
    }
    try {
      await api.patch(`/api/shortlist/${t.target_id}`, { status: to, version: t.version });
      toast(`${t.name}: ${STATUS_LABEL[t.status]} → ${STATUS_LABEL[to]}`);
    } catch (e) { toast(e.message, 'err', 'Move refused by the database'); }
    load();
  }

  function edit(t, message = null, thenStatus = null) {
    const prio = h('select', {}, [1, 2, 3, 4, 5].map(n => h('option', { value: n, selected: n === t.priority }, `P${n}`)));
    const role = h('select', {}, h('option', { value: '' }, '–'), ROLES.map(([k, l]) => h('option', { value: k, selected: k === t.role_code }, l)));
    const fee = h('input', { type: 'number', min: 0, step: 0.5, value: t.max_fee_eur ? t.max_fee_eur / 1e6 : '' });
    const notes = h('textarea', { rows: 4, maxlength: 1000 }, t.notes || '');
    modal(`${t.name}`, [
      message ? h('div', { class: 'note warn' }, message) : null,
      h('div', { class: 'grid g3' }, field('Priority', prio), field('Role', role), field('Max fee (€m)', fee)),
      field('Notes', notes),
      t.status !== 'signed' && (auth.user.role !== 'scout' || t.added_by === auth.user.display_name)
        ? h('button', { class: 'btn danger', type: 'button', onclick: async () => {
          if (!confirm(`Remove ${t.name} from the shortlist? Its history goes with it.`)) return;
          try { await api.del(`/api/shortlist/${t.target_id}`); toast('Removed'); document.getElementById('modal-root').innerHTML = ''; load(); }
          catch (e) { toast(e.message, 'err'); }
        } }, 'Remove from shortlist') : null,
    ], [{ label: thenStatus ? `Save and ${ACTION[thenStatus].toLowerCase()}` : 'Save', kind: 'primary', onClick: async () => {
      const body = { version: t.version, priority: Number(prio.value), role_code: role.value || null,
        max_fee_eur: fee.value ? Math.round(Number(fee.value) * 1e6) : null, notes: notes.value.trim() || null };
      if (thenStatus) body.status = thenStatus;
      await api.patch(`/api/shortlist/${t.target_id}`, body);
      toast(thenStatus ? `${t.name}: negotiations opened` : 'Saved');
      load();
    } }]);
  }

  async function history(t) {
    const rows = await api.get(`/api/shortlist/${t.target_id}/history`);
    modal(`${t.name}: pipeline history`, [
      h('p', { class: 'muted' }, 'target_events is append-only: rows are written by a SECURITY DEFINER trigger and the application login cannot insert, change or delete them.'),
      table([
        { label: 'When', render: r => fmt.date(r.changed_at) + ' ' + new Date(r.changed_at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) },
        { label: 'Move', render: r => r.from_status ? `${STATUS_LABEL[r.from_status]} → ${STATUS_LABEL[r.to_status]}` : 'Added' },
        { label: 'By', key: 'changed_by' },
      ], rows)]);
  }

  function stat(label, value) {
    return h('div', { class: 'tile' }, h('div', { class: 'label' }, label), h('div', { class: 'value' }, value));
  }
  await load();
}

