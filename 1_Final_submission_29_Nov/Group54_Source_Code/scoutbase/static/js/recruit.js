// Shared recruitment components: value verdicts, the AI range bar, score breakdowns,
// pipeline statuses and the "add to shortlist" dialog. Every page renders them the same way.
import { api, auth } from './api.js';
import { h, fmt, field, modal, toast, esc, tooltip, hideTip } from './ui.js';
import { requireLogin } from './app.js';

export const ROLES = [
  ['GK', 'Goalkeeper'], ['CB', 'Centre-back'], ['LB', 'Left-back'], ['RB', 'Right-back'], ['DM', 'Defensive mid'],
  ['CM', 'Central mid'], ['AM', 'Attacking mid'], ['LW', 'Left winger'], ['RW', 'Right winger'], ['ST', 'Striker'],
];
export const ROLE_LABEL = Object.fromEntries(ROLES);

// a detailed position's natural role (for "how does he compare with my squad there?")
export const POSITION_ROLE = {
  'Goalkeeper': 'GK', 'Centre-Back': 'CB', 'Sweeper': 'CB', 'Left-Back': 'LB', 'Right-Back': 'RB',
  'Defensive Midfield': 'DM', 'Central Midfield': 'CM', 'Attacking Midfield': 'AM', 'Left Midfield': 'LW',
  'Right Midfield': 'RW', 'Left Winger': 'LW', 'Right Winger': 'RW', 'Second Striker': 'AM', 'Centre-Forward': 'ST',
  'Defender': 'CB', 'Midfield': 'CM', 'Attack': 'ST',
};

export const STATUSES = [
  ['identified', 'Identified'], ['scouting', 'Scouting'], ['shortlisted', 'Shortlisted'],
  ['negotiating', 'Negotiating'], ['signed', 'Signed'], ['rejected', 'Rejected'],
];
export const STATUS_LABEL = Object.fromEntries(STATUSES);

export function statusPill(status) {
  if (!status) return null;
  return h('span', { class: `stage stage-${status}` }, STATUS_LABEL[status] || status);
}

const VERDICT = {
  undervalued: ['good', 'Below AI range', 'The market price is below the model’s 80% range: potential bargain'],
  overvalued: ['warn', 'Above AI range', 'The market price is above the model’s 80% range: you would pay a premium'],
  fair: ['', 'Fairly priced', 'The market price is inside the model’s 80% range'],
};
export function verdictChip(verdict) {
  if (!verdict) return h('span', { class: 'muted' }, '–');
  const [cls, label, title] = VERDICT[verdict] || ['', verdict, ''];
  return h('span', { class: `verdict ${cls}`, title }, label);
}

// The model's 80% interval as a bar on a log scale, with its median and the market price.
export function aiRange({ low, predicted, high, market }, { compact = false } = {}) {
  if (!predicted) return h('span', { class: 'muted' }, 'Not scored');
  const vals = [low, high, market].filter(v => v > 0);
  const lo = Math.log(Math.min(...vals) * 0.8), hi = Math.log(Math.max(...vals) * 1.25);
  const pos = v => `${Math.max(0, Math.min(100, (Math.log(v) - lo) / (hi - lo) * 100))}%`;
  const bar = h('div', { class: `ai-range ${compact ? 'compact' : ''}`, role: 'img',
    'aria-label': `AI fair value ${fmt.eur(predicted)} (80% range ${fmt.eur(low)} to ${fmt.eur(high)}); market price ${fmt.eur(market)}`,
    onmousemove: e => tooltip(e, `<b>AI fair value ${esc(fmt.eur(predicted))}</b>80% range ${esc(fmt.eur(low))} – ${esc(fmt.eur(high))}<br>Market price ${esc(fmt.eur(market))}`),
    onmouseleave: hideTip },
    h('i', { class: 'band', style: { left: pos(low), width: `calc(${pos(high)} - ${pos(low)})` } }),
    h('i', { class: 'mid', style: { left: pos(predicted) } }),
    market ? h('i', { class: 'mkt', style: { left: pos(market) } }) : null);
  if (compact) return bar;
  return h('div', {}, bar, h('div', { class: 'ai-range-legend' },
    h('span', {}, h('i', { class: 'band' }), `AI 80% range ${fmt.eur(low)} – ${fmt.eur(high)}`),
    h('span', {}, h('i', { class: 'mid' }), `fair value ${fmt.eur(predicted)}`),
    market ? h('span', {}, h('i', { class: 'mkt' }), `market ${fmt.eur(market)}`) : null));
}

export const COMPONENTS = [
  ['quality', 'Quality', 'His Scoutbase rating'],
  ['upgrade', 'Upgrade', 'How much better than your best option in the role'],
  ['value', 'Value', 'AI fair value against his market price'],
  ['youth', 'Age', 'Years before decline, resale value'],
  ['availability', 'Fitness', 'Injury record (halved if injured now)'],
  ['contract', 'Contract', 'Leverage: a short contract is cheaper'],
  ['style', 'Style', 'Similarity of playing style to your reference player'],
];

// A score as a stacked bar: each segment is one weighted component's contribution.
export function scoreBar(row, weights) {
  const parts = COMPONENTS.filter(([k]) => row[`c_${k}`] !== undefined && row[`c_${k}`] !== null && weights[k]);
  const total = parts.reduce((s, [k]) => s + weights[k], 0) || 1;
  const tip = parts.map(([k, label]) => `${label}: ${Math.round(row[`c_${k}`] * 100)}/100 × weight ${weights[k]}`).join('<br>');
  return h('div', { class: 'score-cell', onmousemove: e => tooltip(e, `<b>Score ${row.score}</b>${tip}`), onmouseleave: hideTip },
    h('b', {}, fmt.num(row.score, 0)),
    h('div', { class: 'score-bar', role: 'img', 'aria-label': `Score ${row.score} of 100` },
      parts.map(([k]) => h('i', { class: `seg-${k}`, style: { width: `${row[`c_${k}`] * weights[k] / total * 100}%` } }))));
}

export function scoreLegend(weights = null) {
  return h('div', { class: 'legend score-legend' }, COMPONENTS.filter(([k]) => !weights || weights[k]).map(([k, label, title]) =>
    h('span', { title }, h('i', { class: `seg-${k}` }), label)));
}

export function contractText(months) {
  if (months === null || months === undefined) return h('span', { class: 'muted' }, 'unknown');
  const cls = months <= 12 ? 'status warn' : '';
  return h('span', { class: cls }, months <= 0 ? 'expired' : months < 24 ? `${months} months` : `${fmt.num(months / 12, 1)} yrs`);
}

// Add a player to the club's shortlist (the database refuses own players and duplicates).
export function addToShortlist(player, { role = null, onDone = null } = {}) {
  if (!requireLogin('Sign in as club staff to build your shortlist.')) return;
  if (!auth.user.club_id) { toast('Your account is not attached to a club.', 'err'); return; }
  const roleSel = h('select', {}, h('option', { value: '' }, '–'), ROLES.map(([k, l]) =>
    h('option', { value: k, selected: k === (role || POSITION_ROLE[player.position]) }, l)));
  const prio = h('select', {}, [1, 2, 3, 4, 5].map(n => h('option', { value: n, selected: n === 2 }, `P${n}${n === 1 ? ' – top' : ''}`)));
  const fee = h('input', { type: 'number', min: 0, step: 0.5,
    placeholder: player.market_value_eur ? `value ${fmt.eur(player.market_value_eur)}` : 'optional' });
  const notes = h('textarea', { rows: 3, maxlength: 1000, placeholder: 'Why him? What should the scouts check?' });
  modal(`Add ${player.name} to the ${auth.user.club_name || 'club'} shortlist`, [
    h('div', { class: 'grid g3' }, field('For the role', roleSel), field('Priority', prio), field('Max fee (€m)', fee)),
    field('Notes', notes),
    h('div', { class: 'note' }, 'Shared with your club’s recruitment staff. Targets start as ', h('b', {}, 'Identified'),
      '; only a manager can open negotiations, and only with a maximum fee set.'),
  ], [{ label: 'Add to shortlist', kind: 'primary', onClick: async () => {
    const row = await api.post('/api/shortlist', { player_id: player.player_id, role_code: roleSel.value || null,
      priority: Number(prio.value), max_fee_eur: fee.value ? Math.round(Number(fee.value) * 1e6) : null,
      notes: notes.value.trim() || null });
    toast(`${player.name} added to the shortlist`);
    if (onDone) onDone(row);
  } }]);
}

// the demo story in one click: Newcastle United's manager
export async function demoLogin(username = 'manager') {
  const session = await api.post('/api/auth/login', { username, password: 'Scoutbase2003!' });
  auth.set(session);
  toast(`Signed in as ${session.user.display_name} – ${session.user.club_name}`);
}
