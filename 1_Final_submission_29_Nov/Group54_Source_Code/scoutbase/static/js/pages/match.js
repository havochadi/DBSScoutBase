import { api } from '../api.js';
import { h, clear, fmt, card, table, tabs, seg, spinner, empty, modal, linkPlayer } from '../ui.js';
import { pitch, shotMap, heatmap, passNetwork, freezeFrame } from '../pitch.js';
import { theme, chartBox } from '../charts.js';

export async function render(root, id) {
  const d = await api.get(`/api/matches/${id}`);
  const m = d.match;
  const t = theme();
  // StatsBomb stores full legal names on events; lineups carry the familiar nickname
  const nick = Object.fromEntries([...m.home.lineup, ...m.away.lineup].map(p => [p.player_id, p.nickname || p.name]));
  const rename = (e) => { if (e.player && nick[e.player.id]) e.player.name = nick[e.player.id]; return e; };
  d.key_events.forEach(rename);
  const colors = { [m.home.team_id]: t.pg, [m.away.team_id]: t.mongo };
  const body = h('div');
  const legend = h('div', { class: 'legend' },
    h('span', {}, h('i', { style: { background: t.pg } }), m.home.name), h('span', {}, h('i', { style: { background: t.mongo } }), m.away.name));

  root.append(
    h('div', { class: 'crumbs' }, h('a', { href: '#/matches' }, 'Matches'), ' / ', `${m.competition.name} ${m.competition.season}`),
    h('div', { class: 'card', style: { marginBottom: '16px' } },
      h('div', { class: 'scoreline' },
        h('div', { class: 'team' }, m.home.name, h('div', { class: 'muted', style: { fontSize: '12px', fontWeight: 500 } }, `xG ${fmt.num(m.home.stats?.xg, 2)} · ${(m.home.managers || []).map(x => x.name).join(', ')}`)),
        h('div', { class: 'score' }, `${m.home.score} – ${m.away.score}`),
        h('div', { class: 'team' }, m.away.name, h('div', { class: 'muted', style: { fontSize: '12px', fontWeight: 500 } }, `xG ${fmt.num(m.away.stats?.xg, 2)} · ${(m.away.managers || []).map(x => x.name).join(', ')}`))),
      h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '10px' } },
        h('span', { class: 'pill' }, m.stage || ''), h('span', { class: 'muted' }, fmt.date(m.date)),
        m.stadium ? h('span', { class: 'muted' }, m.stadium.name) : null, m.referee ? h('span', { class: 'muted' }, `Referee ${m.referee.name}`) : null,
        (m.tags || []).map(x => h('span', { class: 'pill brand' }, x)), h('span', { class: 'engine mongo' }, 'MongoDB')),
      keyEvents(d.key_events, m)));

  const tb = tabs([{ key: 'shots', label: 'Shot map' }, { key: 'xg', label: 'xG race' }, { key: 'network', label: 'Pass network' },
    { key: 'heat', label: 'Heatmap' }, { key: 'stats', label: 'Team stats' }, { key: 'lineups', label: 'Lineups' }], 'shots', (k) => show(k));
  root.append(tb.el, body);

  async function show(k) {
    clear(body).append(spinner());
    const el = await VIEWS[k]();
    clear(body).append(el);
  }

  const VIEWS = {
    async shots() {
      const shots = (await api.get(`/api/matches/${id}/shots`)).map(rename);
      const pz = pitch();
      const detail = h('div', {}, empty('Click a shot to see the freeze frame - positions of every player at the moment of the shot (an embedded array inside the shot document).'));
      shotMap(pz.data, shots, { color: (s) => colors[s.team.id], mirror: (s) => s.team.id === m.away.team_id,
        onClick: (s) => showFreeze(s) });
      function showFreeze(s) {
        const fz = pitch();
        freezeFrame(fz.data, s, colors[s.team.id], colors[s.team.id] === t.pg ? t.mongo : t.pg);
        clear(detail).append(h('div', { class: 'row', style: { marginBottom: '8px' } }, h('b', {}, s.player?.name), h('span', { class: 'muted' },
          `${s.minute}' · ${s.outcome} · xG ${fmt.num(s.xg, 2)} · ${s.shot?.body_part || ''} · ${s.play_pattern || ''}`)), fz.svg);
      }
      return h('div', { class: 'grid g2' },
        card('Shots', { sub: `${m.home.name} attack →, ${m.away.name} attack ← · size = xG · filled = goal`, engine: 'mongo' }, pz.svg, legend),
        card('Freeze frame', { sub: 'shot.freeze_frame (nested array of player positions)', engine: 'mongo' }, detail));
    },

    async xg() {
      const shots = (await api.get(`/api/matches/${id}/shots`)).map(rename);
      const series = [m.home, m.away].map((side) => {
        let acc = 0;
        const pts = [{ x: 0, y: 0 }];
        for (const s of shots.filter(x => x.team.id === side.team_id && x.period < 5)) {
          acc += s.xg || 0;
          pts.push({ x: s.minute + s.second / 60, y: +acc.toFixed(3), goal: s.outcome === 'Goal', name: s.player?.name });
        }
        pts.push({ x: Math.max(90, ...shots.map(s => s.minute)), y: +acc.toFixed(3) });
        return { label: side.name, points: pts, color: colors[side.team_id] };
      });
      const { wrap, canvas } = chartBox(320);
      setTimeout(() => {
        const C = window.Chart;
        const prev = C.getChart(canvas); if (prev) prev.destroy();
        new C(canvas, { type: 'line', data: { datasets: series.map(s => ({ label: s.label, data: s.points, borderColor: s.color,
          backgroundColor: s.color, stepped: 'after', borderWidth: 2,
          pointRadius: s.points.map(p => p.goal ? 6 : 0), pointBackgroundColor: s.color, pointBorderColor: t.surface, pointBorderWidth: 2 })) },
          options: { responsive: true, maintainAspectRatio: false, parsing: false, animation: { duration: 250 },
            scales: { x: { type: 'linear', min: 0, grid: { color: t.grid }, ticks: { color: t.muted, callback: v => `${v}'` } },
              y: { beginAtZero: true, grid: { color: t.grid }, ticks: { color: t.muted } } },
            plugins: { legend: { labels: { color: t.text2, boxWidth: 10 } },
              tooltip: { callbacks: { label: (it) => `${it.dataset.label}: ${it.parsed.y.toFixed(2)} xG${it.raw.goal ? ` - GOAL (${it.raw.name})` : ''}` } } } } });
      }, 0);
      return card('Cumulative expected goals', { sub: 'dots = goals; shoot-out penalties excluded', engine: 'mongo' }, wrap);
    },

    async network() {
      const out = h('div');
      const draw = async (teamId) => {
        out.classList.add('skeleton');
        const r = await api.get(`/api/matches/${id}/passnetwork`, { team_id: teamId });
        const pz = pitch();
        passNetwork(pz.data, r.nodes, r.edges, colors[teamId]);
        clear(out).classList.remove('skeleton');
        out.append(h('p', { class: 'muted', style: { fontSize: '12px' } },
          `Completed passes until the first substitution (minute ${r.until_minute}); links with 3+ passes. Nodes sit at each player's average pass origin.`), pz.svg);
      };
      await draw(m.home.team_id);
      return card('Pass network', { sub: 'one aggregation: $match → $facet { nodes: $group avg position, edges: $group passer→receiver }', engine: 'mongo',
        right: seg([[m.home.team_id, m.home.name], [m.away.team_id, m.away.name]], m.home.team_id, (k) => draw(Number(k))) }, out);
    },

    async heat() {
      const out = h('div');
      const players = [...m.home.lineup, ...m.away.lineup].filter(p => p.minutes > 0);
      const who = h('select', {}, h('option', { value: `t${m.home.team_id}` }, `${m.home.name} (team)`), h('option', { value: `t${m.away.team_id}` }, `${m.away.name} (team)`),
        players.map(p => h('option', { value: `p${p.player_id}` }, `${p.nickname || p.name} (${Math.round(p.minutes)}')`)));
      const type = h('select', {}, [['', 'All events'], ['Pass', 'Passes'], ['Carry', 'Carries'], ['Pressure', 'Pressures'], ['Ball Receipt*', 'Receipts'], ['Duel', 'Duels']]
        .map(([v, l]) => h('option', { value: v }, l)));
      const draw = async () => {
        out.classList.add('skeleton');
        const v = who.value;
        const params = { type: type.value || null };
        if (v[0] === 't') params.team_id = v.slice(1); else params.player_id = v.slice(1);
        const cells = await api.get(`/api/matches/${id}/heatmap`, params);
        const pz = pitch({ stripes: false });
        heatmap(pz.data, cells);
        clear(out).classList.remove('skeleton');
        out.append(pz.svg);
      };
      who.onchange = draw; type.onchange = draw;
      await draw();
      return card('Heatmap', { sub: 'locations binned into 10×10-yard cells with $floor + $group (attacking →)', engine: 'mongo',
        right: h('div', { class: 'row tight' }, who, type) }, out);
    },

    async stats() {
      const a = m.home.stats || {}, b = m.away.stats || {};
      const bar = (label, x, y, f = (v) => v) => {
        const tot = (Number(x) || 0) + (Number(y) || 0) || 1;
        return h('div', { class: 'statbar' }, h('div', { class: 'lbl' }, label), h('b', {}, f(x)),
          h('div', { class: 'track' }, h('i', { style: { width: `${100 * (x || 0) / tot}%` } }), h('i', { style: { width: `${100 * (y || 0) / tot}%` } })),
          h('b', { style: { textAlign: 'right' } }, f(y)));
      };
      return card('Team stats', { sub: 'computed at load time with one $group over all events, then $set into each match', engine: 'mongo' },
        legend,
        bar('Possession (pass share %)', a.possession, b.possession), bar('Shots', a.shots, b.shots), bar('On target', a.on_target, b.on_target),
        bar('Expected goals', a.xg, b.xg, (v) => fmt.num(v, 2)), bar('Big chances (xG ≥ 0.3)', a.big_chances, b.big_chances),
        bar('Passes', a.passes, b.passes), bar('Pass accuracy %', a.pass_pct, b.pass_pct));
    },

    async lineups() {
      const side = (s) => card(s.name, { sub: 'embedded array in the match document', engine: 'mongo' }, table([
        { label: '#', align: 'r', key: 'jersey' },
        { label: 'Player', render: p => p.tm_id ? linkPlayer(p.tm_id, p.nickname || p.name) : h('a', { class: 'link', href: `#/sbplayer/${p.player_id}` }, p.nickname || p.name) },
        { label: 'Position', key: 'position' }, { label: 'Min', align: 'r', render: p => Math.round(p.minutes) },
        { label: '', render: p => [p.starter ? null : h('span', { class: 'pill' }, 'sub'), (p.cards || []).map(c => h('span', { class: 'pill bad' }, c.card_type))] },
        { label: 'TM link', render: p => p.tm_id ? h('span', { class: 'status good' }, '✓') : h('span', { class: 'muted' }, '–') },
      ], [...s.lineup].sort((x, y) => (y.starter - x.starter) || (y.minutes - x.minutes))));
      return h('div', { class: 'grid g2' }, side(m.home), side(m.away));
    },
  };
  await show('shots');
}

function keyEvents(events, m) {
  if (!events.length) return null;
  const icon = (e) => {
    if (e.type === 'Shot' || e.type === 'Own Goal Against') return h('span', { title: 'Goal' }, '●');
    const red = (e.bad_behaviour?.card || e.foul_committed?.card || '').includes('Red');
    return h('span', { title: red ? 'Red card' : 'Yellow card', style: { display: 'inline-block', width: '8px', height: '11px',
      borderRadius: '2px', background: red ? 'var(--bad)' : 'var(--warn)', verticalAlign: '-1px' } });
  };
  const goals = events.filter(e => e.type !== 'Substitution' && e.period < 5);
  return h('div', { class: 'grid g2', style: { marginTop: '12px' } }, [m.home, m.away].map(side => h('div', { style: { textAlign: side === m.home ? 'right' : 'left' } },
    goals.filter(e => e.team.id === side.team_id).map(e => h('div', { style: { fontSize: '12.5px', color: 'var(--text-2)' } },
      icon(e), ` ${e.player?.name || ''} ${e.minute}'${e.shot?.type === 'Penalty' ? ' (pen)' : ''}${e.type === 'Own Goal Against' ? ' (og)' : ''}`)))));
}
