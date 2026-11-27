// Vertical pitch with formation slots (squad builder + dream XI).
import { h, s, fmt, tooltip, hideTip, esc } from './ui.js';

const LINK_STYLE = {
  3: { stroke: 'var(--brand)', opacity: .95, dash: null, label: 'Strong (same club)' },
  2: { stroke: 'var(--brand)', opacity: .55, dash: null, label: 'Good' },
  1: { stroke: 'var(--warn)', opacity: .7, dash: null, label: 'Weak' },
  0: { stroke: 'var(--muted)', opacity: .5, dash: '1.2 1.2', label: 'None' },
};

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

export function squadPitch(slots, { links = [], onSlot = null, selected = null, showChem = true } = {}) {
  const box = h('div', { class: 'squad-pitch' });
  box.appendChild(markings());
  const starters = slots.filter(sl => sl.is_starter !== false);
  const pos = Object.fromEntries(starters.map(sl => [sl.slot_code, sl]));
  if (links.length) {
    const svg = s('svg', { class: 'lines', viewBox: '0 0 100 100', preserveAspectRatio: 'none' });
    for (const l of links) {
      const a = pos[l.slot_a], b = pos[l.slot_b];
      if (!a || !b) continue;
      const st = LINK_STYLE[l.strength ?? 0];
      svg.appendChild(s('line', {
        x1: a.x, y1: 100 - a.y, x2: b.x, y2: 100 - b.y, stroke: st.stroke, 'stroke-opacity': st.opacity,
        'vector-effect': 'non-scaling-stroke', 'stroke-dasharray': st.dash ? '6 5' : null,
        'stroke-linecap': 'round', style: `stroke-width:${l.strength >= 2 ? 3 : 2}px`,
      }));
    }
    box.appendChild(svg);
  }
  for (const sl of starters) box.appendChild(slotEl(sl, { onSlot, selected, showChem, absolute: true }));
  return box;
}

export function slotEl(sl, { onSlot, selected, showChem, absolute = false }) {
  const filled = !!sl.player_id;
  const el = h('div', {
    class: `slot ${filled ? 'filled' : ''} ${selected === sl.slot_code ? 'selected' : ''}`,
    style: absolute ? { left: `${sl.x}%`, top: `${100 - sl.y}%` } : null,
    tabindex: onSlot ? 0 : null, role: onSlot ? 'button' : null,
    'aria-label': filled ? `${sl.slot_code}: ${sl.name}` : `Empty slot ${sl.slot_code}`,
    onclick: onSlot ? () => onSlot(sl) : null,
    onkeydown: onSlot ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSlot(sl); } } : null,
    onmousemove: filled ? (e) => tooltip(e, `<b>${esc(sl.name)}</b>${esc(sl.position || '')} · ${esc(sl.club_name || '')}<br>` +
      `Value ${fmt.eur(sl.market_value_eur)} · Rating ${sl.rating ?? '–'}${sl.fit ? ` · Fit ${sl.fit}%` : ''}` +
      `${sl.chemistry !== null && sl.chemistry !== undefined ? ` · Chem ${sl.chemistry}/10` : ''}`) : null,
    onmouseleave: filled ? hideTip : null,
  },
    h('div', { class: 'shirt' }, filled ? (sl.rating ?? '•') : (sl.role_code === 'SUB' ? '+' : sl.slot_code)),
    filled ? h('div', { class: 'nm' }, (sl.name || '').split(' ').slice(-1)[0]) : h('div', { class: 'meta' }, sl.role_label || sl.slot_code),
    filled ? h('div', { class: 'meta' }, fmt.eur(sl.market_value_eur)) : null,
    filled && sl.is_captain ? h('span', { class: 'cap', title: 'Captain' }, 'C') : null,
    filled && showChem && sl.chemistry !== null && sl.chemistry !== undefined
      ? h('span', { class: 'chem', title: 'Player chemistry (0-10)' }, sl.chemistry) : null);
  return el;
}

export function linkLegend() {
  return h('div', { class: 'legend' }, [3, 2, 1, 0].map(k => h('span', {},
    h('i', { style: { background: LINK_STYLE[k].stroke, opacity: LINK_STYLE[k].opacity, height: '3px', width: '16px' } }),
    LINK_STYLE[k].label)));
}
