// SVG football pitch in StatsBomb coordinates (x 0-120 goal-to-goal, y 0-80, origin top-left).
import { s, tooltip, hideTip, esc, fmt } from './ui.js';

export function pitch({ stripes = true } = {}) {
  const svg = s('svg', { class: 'pitch', viewBox: '-3 -3 126 86', role: 'img', 'aria-label': 'Football pitch' });
  const base = s('g');
  base.appendChild(s('rect', { class: 'ground', x: -3, y: -3, width: 126, height: 86 }));
  if (stripes) for (let i = 0; i < 12; i += 2) base.appendChild(s('rect', { class: 'stripe', x: i * 10, y: 0, width: 10, height: 80 }));
  const L = (d) => base.appendChild(s('path', { class: 'line', d }));
  L('M0 0 H120 V80 H0 Z');
  L('M60 0 V80');
  base.appendChild(s('circle', { class: 'line', cx: 60, cy: 40, r: 10 }));
  base.appendChild(s('circle', { class: 'spot', cx: 60, cy: 40, r: .6 }));
  L('M0 18 H18 V62 H0'); L('M120 18 H102 V62 H120');
  L('M0 30 H6 V50 H0'); L('M120 30 H114 V50 H120');
  L('M0 36 H-2 V44 H0'); L('M120 36 H122 V44 H120');
  base.appendChild(s('circle', { class: 'spot', cx: 12, cy: 40, r: .6 }));
  base.appendChild(s('circle', { class: 'spot', cx: 108, cy: 40, r: .6 }));
  L('M18 32.7 A10 10 0 0 1 18 47.3'); L('M102 32.7 A10 10 0 0 0 102 47.3');
  svg.appendChild(base);
  const data = s('g');
  const overlay = s('g');
  svg.appendChild(data);
  svg.appendChild(overlay);
  return { svg, data, overlay };
}

/** Convert a mouse event to pitch coordinates. */
export function toPitch(svg, evt) {
  const pt = svg.createSVGPoint();
  pt.x = evt.clientX; pt.y = evt.clientY;
  const p = pt.matrixTransform(svg.getScreenCTM().inverse());
  return [Math.max(0, Math.min(120, p.x)), Math.max(0, Math.min(80, p.y))];
}

/** Shots: area ~ xG; goals filled, misses hollow. `mirror` flips a team to attack left. */
export function shotMap(layer, shots, { color, mirror = () => false, onClick = null } = {}) {
  for (const sh of shots) {
    if (!sh.loc) continue;
    const [x, y] = mirror(sh) ? [120 - sh.loc[0], 80 - sh.loc[1]] : sh.loc;
    const r = 0.9 + 4.2 * Math.sqrt(sh.xg || 0.01);
    const c = color(sh);
    const dot = s('circle', {
      cx: x, cy: y, r, fill: sh.is_goal || sh.outcome === 'Goal' ? c : c + '33', stroke: c, 'stroke-width': .45,
      style: `cursor:${onClick ? 'pointer' : 'default'}`,
      onmousemove: (e) => tooltip(e, `<b>${esc(sh.player?.name || '')}</b>${sh.minute !== undefined ? `${sh.minute}' · ` : ''}xG ${Number(sh.xg || 0).toFixed(2)} · ${esc(sh.outcome || '')}${sh.shot?.body_part ? ` · ${esc(sh.shot.body_part)}` : ''}${sh.penalty ? ' · penalty' : ''}`),
      onmouseleave: hideTip,
      onclick: onClick ? () => onClick(sh) : null,
    });
    layer.appendChild(dot);
  }
}

/** Grid heatmap: single-hue sequential intensity. */
export function heatmap(layer, cells, { cell = 10, color = 'var(--pg)' } = {}) {
  const max = Math.max(1, ...cells.map(c => c.n));
  for (const c of cells) {
    layer.appendChild(s('rect', {
      x: c.x * cell + .15, y: c.y * cell + .15, width: cell - .3, height: cell - .3, rx: .8,
      fill: color, 'fill-opacity': (0.06 + 0.84 * (c.n / max)).toFixed(3),
      onmousemove: (e) => tooltip(e, `<b>${c.n} events</b>x ${c.x * cell}-${(c.x + 1) * cell}, y ${c.y * cell}-${(c.y + 1) * cell}`),
      onmouseleave: hideTip,
    }));
  }
}

/** Pass network: nodes at average pass location, edge width ~ passes between the pair. */
export function passNetwork(layer, nodes, edges, color, { highlight = null, highlightColor = 'var(--mongo)', highlightLabel = null } = {}) {
  const pos = Object.fromEntries(nodes.map(n => [n._id, n]));
  const maxE = Math.max(1, ...edges.map(e => e.n));
  for (const e of edges) {
    const a = pos[e._id.a], b = pos[e._id.b];
    if (!a || !b) continue;
    layer.appendChild(s('line', { x1: a.x, y1: a.y, x2: b.x, y2: b.y, stroke: color, 'stroke-linecap': 'round',
      'stroke-width': (0.3 + 1.8 * e.n / maxE).toFixed(2), 'stroke-opacity': (0.25 + 0.6 * e.n / maxE).toFixed(2),
      onmousemove: (ev) => tooltip(ev, `<b>${e.n} passes</b>${esc(a.name)} → ${esc(b.name)}`), onmouseleave: hideTip }));
  }
  const maxN = Math.max(1, ...nodes.map(n => n.passes));
  for (const n of nodes) {
    const r = 1.4 + 2.2 * Math.sqrt(n.passes / maxN);
    const me = highlight !== null && n._id === highlight;
    layer.appendChild(s('circle', { cx: n.x, cy: n.y, r: me ? r + .6 : r, fill: me ? highlightColor : color, stroke: me ? 'var(--text)' : 'var(--surface)', 'stroke-width': me ? .6 : .5,
      onmousemove: (ev) => tooltip(ev, `<b>${esc(n.name)}</b>${n.passes} completed passes`), onmouseleave: hideTip }));
    const last = me && highlightLabel ? highlightLabel : (n.name || '').split(' ').slice(-1)[0];
    layer.appendChild(s('text', { x: n.x, y: n.y - r - 1, 'text-anchor': 'middle', 'font-size': 2.4,
      fill: me ? highlightColor : 'var(--text)', 'font-weight': me ? 800 : 600, style: 'pointer-events:none' }, last));
  }
}

/** Drag a rectangle on the pitch; calls onSelect([x1,y1,x2,y2]). */
export function zoneSelector(svg, overlay, onSelect, initial = null) {
  let start = null;
  const rect = s('rect', { fill: 'var(--brand)', 'fill-opacity': .12, stroke: 'var(--brand)', 'stroke-width': .5,
    'stroke-dasharray': '1.5 1', visibility: 'hidden', rx: .5 });
  overlay.appendChild(rect);
  const draw = (a, b) => {
    const x = Math.min(a[0], b[0]), y = Math.min(a[1], b[1]);
    rect.setAttribute('x', x); rect.setAttribute('y', y);
    rect.setAttribute('width', Math.abs(a[0] - b[0])); rect.setAttribute('height', Math.abs(a[1] - b[1]));
    rect.setAttribute('visibility', 'visible');
  };
  if (initial) draw([initial[0], initial[1]], [initial[2], initial[3]]);
  svg.style.cursor = 'crosshair';
  svg.addEventListener('pointerdown', (e) => { start = toPitch(svg, e); svg.setPointerCapture(e.pointerId); });
  svg.addEventListener('pointermove', (e) => { if (start) draw(start, toPitch(svg, e)); });
  svg.addEventListener('pointerup', (e) => {
    if (!start) return;
    const end = toPitch(svg, e);
    const box = [Math.min(start[0], end[0]), Math.min(start[1], end[1]), Math.max(start[0], end[0]), Math.max(start[1], end[1])];
    start = null;
    if (box[2] - box[0] < 2 || box[3] - box[1] < 2) return;
    onSelect(box.map(v => Math.round(v * 10) / 10));
  });
}

/** Freeze frame at the moment of a shot: every visible player plus the shot trajectory. */
export function freezeFrame(layer, shot, shooterColor, oppColor) {
  const [x, y] = shot.loc;
  if (shot.end_loc) layer.appendChild(s('line', { x1: x, y1: y, x2: shot.end_loc[0], y2: shot.end_loc[1],
    stroke: shooterColor, 'stroke-width': .5, 'stroke-dasharray': '1.2 .8' }));
  for (const p of (shot.shot?.freeze_frame || [])) {
    const [px, py] = p.loc;
    const gk = p.position === 'Goalkeeper';
    layer.appendChild(s('circle', { cx: px, cy: py, r: 1.3, fill: p.teammate ? shooterColor : (gk ? 'var(--surface)' : oppColor),
      stroke: p.teammate ? 'var(--surface)' : oppColor, 'stroke-width': gk ? .6 : .3,
      onmousemove: (e) => tooltip(e, `<b>${esc(p.player?.name || '')}</b>${esc(p.position || '')}${p.teammate ? ' · teammate' : ' · opponent'}`),
      onmouseleave: hideTip }));
  }
  layer.appendChild(s('circle', { cx: x, cy: y, r: 1.8, fill: shooterColor, stroke: 'var(--text)', 'stroke-width': .5 }));
  layer.appendChild(s('text', { x, y: y - 2.8, 'text-anchor': 'middle', 'font-size': 2.6, fill: 'var(--text)', 'font-weight': 700 },
    `xG ${fmt.num(shot.xg, 2)}`));
}
