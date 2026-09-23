import { api, traceStore } from '../api.js';
import { h, clear, fmt, card, table, pageHead, field, linkPlayer, s, spinner } from '../ui.js';
import { pitch, zoneSelector } from '../pitch.js';
import { theme } from '../charts.js';

const TYPES = ['Shot', 'Pass', 'Carry', 'Pressure', 'Ball Recovery', 'Interception', 'Duel', 'Clearance', 'Block', 'Dribble', 'Foul Committed', 'Miscontrol'];

export async function render(root) {
  const comps = await api.get('/api/competitions');
  let box = [102, 18, 120, 62];
  const chosen = new Set(['Shot']);
  const comp = h('select', {}, h('option', { value: '' }, 'All five tournaments'), comps.map(c => h('option', { value: c._id }, `${c.name} ${c.season}`)));
  const typeBoxes = h('div', { class: 'chips' }, TYPES.map(t => {
    const cb = h('input', { type: 'checkbox', checked: chosen.has(t), onchange: () => { cb.checked ? chosen.add(t) : chosen.delete(t); run(); } });
    return h('label', { class: 'pill', style: { cursor: 'pointer' } }, cb, t);
  }));
  const pz = pitch();
  const pts = s('g');
  pz.data.appendChild(pts);
  zoneSelector(pz.svg, pz.overlay, (b) => { box = b; run(); }, box);
  const results = h('div');
  const status = h('div', { class: 'muted', style: { fontSize: '12.5px', marginTop: '8px' } });
  comp.onchange = () => run();

  root.append(
    pageHead('Zone lab', 'Drag a rectangle anywhere on the pitch. MongoDB answers with a $geoWithin/$box query on a 2d index over 823,553 event coordinates, and a $facet computes the breakdowns in the same round-trip.'),
    h('div', { class: 'filters' }, field('Tournament', comp)), typeBoxes,
    h('div', { style: { height: '12px' } }),
    h('div', { class: 'grid g2' }, card('Pitch (attacking →)', { sub: 'drag to select a zone', engine: 'mongo' }, pz.svg, status), results));

  async function run() {
    if (!chosen.size) { clear(results); return; }
    results.classList.add('skeleton');
    const t0 = performance.now();
    const r = await api.get('/api/zone', { x1: box[0], y1: box[1], x2: box[2], y2: box[3], types: [...chosen].join(','),
      competition: comp.value || null, sample: 1500 });
    const ms = performance.now() - t0;
    const dbMs = traceStore.entries[0]?.queries?.[0]?.ms;
    clear(pts);
    const th = theme();
    for (const p of r.points) {
      if (!p.loc) continue;
      const isGoal = p.outcome === 'Goal';
      pts.appendChild(s('circle', { cx: p.loc[0], cy: p.loc[1], r: p.type === 'Shot' ? 0.5 + 2.5 * Math.sqrt(p.xg || 0.01) : .55,
        fill: isGoal ? th.brand : (p.type === 'Shot' ? th.mongo : th.pg), 'fill-opacity': p.type === 'Shot' ? .75 : .35 }));
    }
    status.textContent = `Zone x ${box[0]}-${box[2]}, y ${box[1]}-${box[3]} · ${fmt.num(r.total)} events · MongoDB ${fmt.ms(dbMs)} · round-trip ${fmt.ms(ms)}${r.total > 1500 ? " · plotting a random sample of 1,500 ($sample)" : ""}`;
    clear(results).classList.remove('skeleton');
    results.append(
      card('What happened in this zone', { sub: `${fmt.num(r.total)} matching events`, engine: 'mongo' },
        table([{ label: 'Event', render: x => x._id.type }, { label: 'Outcome', render: x => x._id.outcome || '–' },
          { label: 'Count', align: 'r', render: x => fmt.num(x.n) },
          { label: 'xG', align: 'r', render: x => x.xg ? fmt.num(x.xg, 2) : '–' }], r.by_type.slice(0, 14))),
      h('div', { style: { height: '16px' } }),
      card('Most active players here', { engine: 'mongo' },
        table([{ label: 'Player', render: x => x.tm_id ? linkPlayer(x.tm_id, x.name) : h('a', { class: 'link', href: `#/sbplayer/${x._id}` }, x.name) },
          { label: 'Events', align: 'r', render: x => fmt.num(x.n) }], r.top_players)));
  }
  results.append(spinner());
  await run();
}
