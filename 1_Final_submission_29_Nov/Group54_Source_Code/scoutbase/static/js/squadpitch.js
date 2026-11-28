// Vertical pitch with formation slots (transfer plans). Signings are marked, with their fee.
import { h, s, fmt, tooltip, hideTip, esc } from './ui.js';

function markings() {
  // FIFA proportions on a 68 x 88 viewBox (attacking upwards)
  const svg = s('svg', { class: 'lines', viewBox: '0 0 68 88', preserveAspectRatio: 'none', 'aria-hidden': 'true' });
  const P = (d) => svg.appendChild(s('path', { class: 'line', d }));
  P('M1 1 H67 V87 H1 Z'); P('M1 44 H67');
  svg.appendChild(s('circle', { class: 'line', cx: 34, cy: 44, r: 8 }));
  P('M13.85 87 V71 H54.15 V87'); P('M13.85 1 V17 H54.15 V1');
  P('M24.85 87 V82 H43.15 V87'); P('M24.85 1 V6 H43.15 V1');
  P('M27 71 A8 8 0 0 1 41 71'); P('M27 17 A8 8 0 0 0 41 17');
  return svg;
}

export function squadPitch(slots, { onSlot = null, selected = null } = {}) {
  const box = h('div', { class: 'squad-pitch' });
  box.appendChild(markings());
  for (const sl of slots.filter(x => x.is_starter !== false)) box.appendChild(slotEl(sl, { onSlot, selected, absolute: true }));
  return box;
}

export function slotEl(sl, { onSlot, selected, absolute = false }) {
  const filled = !!sl.player_id;
  const signing = sl.source === 'signing';
  return h('div', {
    class: `slot ${filled ? 'filled' : ''} ${signing ? 'signing' : ''} ${selected === sl.slot_code ? 'selected' : ''}`,
    style: absolute ? { left: `${sl.x}%`, top: `${100 - sl.y}%` } : null,
    tabindex: onSlot ? 0 : null, role: onSlot ? 'button' : null,
    'aria-label': filled ? `${sl.slot_code}: ${sl.name}${signing ? ', new signing' : ''}` : `Empty slot ${sl.slot_code}`,
    onclick: onSlot ? () => onSlot(sl) : null,
    onkeydown: onSlot ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSlot(sl); } } : null,
    onmousemove: filled ? (e) => tooltip(e, `<b>${esc(sl.name)}</b>${esc(sl.position || '')} · ${sl.age ?? ''} yrs<br>` +
      `${signing ? `Signing for ${fmt.eur(sl.fee_eur)} from ${esc(sl.club_name || '')}` : 'Current squad'}` +
      `<br>Rating ${sl.rating ?? '–'}${sl.fit ? ` · fit ${sl.fit}%` : ''} · value ${fmt.eur(sl.market_value_eur)}`) : null,
    onmouseleave: filled ? hideTip : null,
  },
    h('div', { class: 'shirt' }, filled ? (sl.rating ?? '•') : (sl.role_code === 'SUB' ? '+' : sl.slot_code)),
    filled ? h('div', { class: 'nm' }, (sl.name || '').split(' ').slice(-1)[0]) : h('div', { class: 'meta' }, sl.role_label || sl.slot_code),
    filled ? h('div', { class: 'meta' }, signing ? `NEW · ${fmt.eur(sl.fee_eur)}` : `${sl.age} yrs`) : null,
    filled && sl.currently_injured ? h('span', { class: 'cap inj', title: 'Currently injured' }, '+') : null);
}
