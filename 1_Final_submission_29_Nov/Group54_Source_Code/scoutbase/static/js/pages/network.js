import { api } from '../api.js';
import { h, clear, fmt, card, pageHead, field, typeahead, linkPlayer, s, spinner, empty, tooltip, hideTip, esc } from '../ui.js';
import { theme } from '../charts.js';

const DEFAULT_FROM = { id: 937958, name: 'Lamine Yamal' };
const DEFAULT_TO = { id: 8198, name: 'Cristiano Ronaldo' };

export async function render(root) {
  const qs = new URLSearchParams((location.hash.split('?')[1]) || '');
  let from = qs.get('from') ? { id: Number(qs.get('from')), name: `#${qs.get('from')}` } : { ...DEFAULT_FROM };
  let to = { ...DEFAULT_TO };
  const pick = (label, get, set) => {
    const input = h('input', { value: get().name, style: { width: '240px' } });
    const wrap = h('label', { class: 'field' }, label, input);
    typeahead(input, async (q) => (await api.get('/api/search', { q })).players.map(p => ({ label: p.name, sub: p.club, value: p })),
      (it) => { set({ id: it.value.player_id, name: it.value.name }); input.value = it.value.name; });
    return wrap;
  };
  const pathOut = h('div');
  const duelOut = h('div');
  const depth = h('select', {}, h('option', { value: 1 }, '1 hop'), h('option', { value: 2, selected: true }, '2 hops'), h('option', { value: 3 }, '3 hops'));

  const findPath = async () => {
    clear(pathOut).append(spinner());
    const r = await api.get('/api/insights/path', { from: from.id, to: to.id });
    clear(pathOut);
    if (!r.path) { pathOut.append(empty('No connection within 6 hops.')); return; }
    const kids = [];
    r.path.forEach((p, i) => {
      if (i > 0) kids.push(h('div', { class: 'edge' }, '→', h('div', {}, (p.via || []).map(v => h('div', {}, `${v.name}`, h('br'), h('small', {}, `from ${String(v.since).slice(0, 4)}`))))));
      kids.push(h('div', { class: 'node' }, linkPlayer(p.player_id, p.name), h('div', { class: 'muted', style: { fontSize: '12px' } }, `${p.position || ''}${p.club ? ' · ' + p.club : ''}`)));
    });
    pathOut.append(h('div', { class: 'row', style: { marginBottom: '10px' } }, h('span', { class: 'hero', style: { fontSize: '36px' } }, r.hops),
      h('span', { class: 'muted' }, `degree${r.hops === 1 ? '' : 's'} of separation between ${r.path[0].name} and ${r.path[r.path.length - 1].name}`)),
      h('div', { class: 'path' }, kids));
  };

  const duel = async () => {
    clear(duelOut).append(spinner());
    const r = await api.get(`/api/insights/network/${from.id}`, { depth: depth.value });
    const t = theme();
    const maxMs = Math.max(r.postgres.ms, r.mongodb.ms);
    const row = (label, x, color) => h('div', { class: 'pct-row', style: { gridTemplateColumns: '120px 1fr 90px' } }, h('span', {}, label),
      h('div', { class: 'bar-meter' }, h('i', { style: { width: `${100 * x.ms / maxMs}%`, background: color } })), h('span', { class: 'num' }, fmt.ms(x.ms)));
    clear(duelOut).append(
      h('div', { class: 'grid g2' },
        h('div', {}, h('div', { class: 'tile' }, h('div', { class: 'label' }, h('span', { class: 'dot pg' }), 'PostgreSQL recursive CTE'),
          h('div', { class: 'value' }, fmt.num(r.postgres.reachable)), h('div', { class: 'sub' }, 'players reachable'))),
        h('div', {}, h('div', { class: 'tile' }, h('div', { class: 'label' }, h('span', { class: 'dot mongo' }), 'MongoDB $graphLookup'),
          h('div', { class: 'value' }, fmt.num(r.mongodb.reachable)), h('div', { class: 'sub' }, 'players reachable')))),
      h('div', { style: { marginTop: '12px' } }, row('PostgreSQL', r.postgres, t.pg), row('MongoDB', r.mongodb, t.mongo)),
      h('p', { class: 'muted', style: { fontSize: '12px' } }, 'Both engines must return the same set - a built-in correctness check. By depth: ',
        Object.entries(r.postgres.by_depth).map(([d, n]) => `${d} hop${d > 1 ? 's' : ''}: ${fmt.num(n)} (SQL) / ${fmt.num(r.mongodb.by_depth[d] || 0)} (Mongo)`).join(' · ')),
      egoGraph(r.sample, t));
  };

  root.append(
    pageHead('Six degrees of football', 'How many dressing rooms separate two players? PostgreSQL answers with a bidirectional breadth-first search written as two recursive CTEs over 852,422 teammate links, then explains each hop with overlapping date ranges (&&) on club spells.'),
    h('div', { class: 'filters' }, pick('From', () => from, (v) => { from = v; }), pick('To', () => to, (v) => { to = v; }),
      h('button', { class: 'btn primary', onclick: findPath }, 'Find the shortest path')),
    card('Shortest teammate path', { engine: 'pg' }, pathOut),
    h('div', { style: { height: '16px' } }),
    card('Engine duel: the same graph question in both databases', { sub: 'who is within N teammate-hops of the "From" player?', engine: 'both',
      right: h('div', { class: 'row tight' }, depth, h('button', { class: 'btn sm', onclick: duel }, 'Run')) }, duelOut));
  await Promise.all([findPath(), duel()]);
}

function egoGraph(sample, t) {
  const W = 100, H = 60, cx = 50, cy = 30;
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, style: 'width:100%;max-width:620px;height:auto;margin:10px auto 0;display:block' });
  const center = sample.nodes.find(n => n.player_id === sample.center);
  const others = sample.nodes.filter(n => n.player_id !== sample.center);
  others.forEach((n, i) => {
    const a = (2 * Math.PI * i) / others.length;
    const x = cx + 42 * Math.cos(a), y = cy + 25 * Math.sin(a);
    svg.appendChild(s('line', { x1: cx, y1: cy, x2: x, y2: y, stroke: t.pg, 'stroke-opacity': .35, 'stroke-width': .25 }));
    svg.appendChild(s('circle', { cx: x, cy: y, r: 1.4, fill: t.pg, style: 'cursor:pointer',
      onmousemove: (e) => tooltip(e, `<b>${esc(n.name)}</b>${esc(n.position_group || '')} · ${fmt.eur(n.market_value_eur)}`), onmouseleave: hideTip,
      onclick: () => { location.hash = `#/player/${n.player_id}`; } }));
  });
  svg.appendChild(s('circle', { cx, cy, r: 3, fill: t.brand }));
  svg.appendChild(s('text', { x: cx, y: cy + 6, 'text-anchor': 'middle', 'font-size': 2.6, fill: 'var(--text)', 'font-weight': 700 }, center ? center.name : ''));
  return h('div', {}, h('div', { class: 'muted', style: { fontSize: '12px' } }, `First-degree teammates (sample of ${others.length})`), svg);
}
