// SQL vs NoSQL: the same questions on the same data in both engines - the full benchmark
// (python -m benchmarks.run) and live runs from the browser, stored in MongoDB.
import { api } from '../api.js';
import { h, clear, fmt, card, table, tabs, spinner, empty, toast } from '../ui.js';
import { theme, chartBox } from '../charts.js';
import { requireLogin } from '../app.js';

export async function render(root) {
  const [workloads, full, history] = await Promise.all([
    api.get('/api/bench/workloads'), api.get('/api/bench/results'), api.get('/api/bench/history')]);
  const t = theme();
  root.append(h('div', { class: 'page-head' },
    h('div', {}, h('small', { class: 'eyebrow' }, 'Performance'), h('h1', {}, 'SQL vs NoSQL'),
      h('p', {}, 'The same questions, on the same match-event data, with the same random parameters: once in PostgreSQL, once in MongoDB.'))));

  if (full) {
    const reads = Object.values(full.reads);
    const pgWins = reads.filter(r => r.winner === 'postgres').length;
    const st = full.storage;
    root.append(h('div', { class: 'kpi-strip', style: { marginBottom: '18px' } },
      kpi('Workloads timed', reads.length, 'median of repeated runs, caches warmed'),
      kpi('PostgreSQL faster', `${pgWins} of ${reads.length}`, 'indexed reads, joins, aggregations'),
      kpi('MongoDB faster', `${reads.length - pgWins} of ${reads.length}`, 'whole nested documents in one read'),
      kpi('Disk for the same data', `${fmt.num(st.mongodb.total_mb, 0)} vs ${fmt.num(st.postgres.total_mb, 0)} MB`, 'MongoDB vs PostgreSQL (compression)')));
  }

  const body = h('div');
  const panels = {
    overview: () => full ? overview(full, t) : noResults(),
    live: () => live(workloads, t),
    load: () => full ? loadAndStorage(full) : noResults(),
    plans: () => full && full.plans ? plansCard(full.plans) : empty('No query plans captured.'),
    history: () => historyCard(history),
  };
  const bar = tabs([
    { key: 'overview', label: 'Read latency' }, { key: 'live', label: 'Run it live' },
    { key: 'load', label: 'Throughput, writes & storage' }, { key: 'plans', label: 'Why: query plans' },
    { key: 'history', label: 'Live run history' },
  ], 'overview', (k) => clear(body).append(panels[k]()));
  root.append(bar.el, body);
  body.append(panels.overview());
}

function kpi(label, value, sub) {
  return h('div', { class: 'kpi' }, h('small', {}, label), h('b', { title: String(value) }, value), h('span', {}, sub));
}
function noResults() {
  return h('div', { class: 'note' }, 'No full results yet. Run ', h('code', {}, 'python -m benchmarks.run'), ' in the project folder (about 4 minutes).');
}

// ------------------------------------------------------------------ read latency
function overview(full, t) {
  const reads = Object.entries(full.reads);
  const { wrap, canvas } = chartBox(70 + reads.length * 46);
  setTimeout(() => {
    const C = window.Chart;
    const prev = C.getChart(canvas); if (prev) prev.destroy();
    new C(canvas, { type: 'bar', data: { labels: reads.map(([k]) => full.workloads[k].title),
      datasets: [{ label: 'PostgreSQL', data: reads.map(([, r]) => r.postgres.median_ms), backgroundColor: t.pg, borderRadius: 4, maxBarThickness: 18 },
        { label: 'MongoDB', data: reads.map(([, r]) => r.mongodb.median_ms), backgroundColor: t.mongo, borderRadius: 4, maxBarThickness: 18 }] },
      options: { indexAxis: 'y', responsive: true, maintainAspectRatio: false,
        scales: { x: { type: 'logarithmic', grid: { color: t.grid }, ticks: { color: t.muted, maxRotation: 0, autoSkip: false, callback: (v) => [0.1, 1, 10, 100, 1000].includes(v) ? `${v} ms` : '' } },
          y: { grid: { display: false }, ticks: { color: t.text2 } } },
        plugins: { legend: { labels: { color: t.text2, boxWidth: 10 } }, tooltip: { callbacks: { label: (it) => `${it.dataset.label}: ${fmt.ms(it.parsed.x)}` } } } } });
  }, 0);
  const env = full.environment;
  return h('div', { class: 'grid' },
    card('Median latency per question', { sub: 'log scale · lower is faster' }, wrap,
      h('p', { class: 'muted small' }, `PostgreSQL ${env.postgres.split(' ')[0]} and MongoDB ${env.mongodb}, each with a 1 GB cache, ${fmt.date(env.timestamp)}. Client-side timing includes fetching every row or document.`)),
    card('Results', { sub: 'median and 95th percentile per operation' }, table([
      { label: 'Question', render: ([k]) => h('div', {}, full.workloads[k].title, h('small', { class: 'block muted' }, full.workloads[k].question || '')) },
      { label: 'PostgreSQL', align: 'r', render: ([, r]) => h('div', {}, fmt.ms(r.postgres.median_ms), h('small', { class: 'block muted' }, `p95 ${fmt.ms(r.postgres.p95_ms)}`)) },
      { label: 'MongoDB', align: 'r', render: ([, r]) => h('div', {}, fmt.ms(r.mongodb.median_ms), h('small', { class: 'block muted' }, `p95 ${fmt.ms(r.mongodb.p95_ms)}`)) },
      { label: 'Faster', render: ([, r]) => winner(r) },
    ], reads)));
}
function winner(r) {
  return h('span', { class: `engine ${r.winner === 'postgres' ? 'pg' : 'mongo'}` }, `${r.winner === 'postgres' ? 'PostgreSQL' : 'MongoDB'} ×${r.speedup}`);
}

// ------------------------------------------------------------------ run live: one workload at a time
function live(workloads, t) {
  const pick = h('select', { 'aria-label': 'Workload' }, workloads.map(w => h('option', { value: w.key }, w.title)));
  const iters = h('select', { 'aria-label': 'Runs' }, [10, 20, 40, 80].map(n => h('option', { value: n, selected: n === 20 }, `${n} runs`)));
  const btn = h('button', { class: 'btn primary' }, '▶ Run on both engines');
  const info = h('div'), out = h('div');
  const show = () => {
    const w = workloads.find(x => x.key === pick.value);
    clear(out);
    clear(info).append(h('p', { class: 'live-question' }, w.question),
      h('div', { class: 'grid g2' },
        h('div', {}, h('small', { class: 'eyebrow' }, 'PostgreSQL'), h('pre', { class: 'code' }, w.sql)),
        h('div', {}, h('small', { class: 'eyebrow' }, 'MongoDB'), h('pre', { class: 'code' }, w.mql))));
  };
  pick.onchange = show;
  btn.onclick = async () => {
    if (!requireLogin('Sign in to run live benchmarks.')) return;
    btn.disabled = true;
    clear(out).append(spinner());
    try {
      const r = await api.post('/api/bench/run', { workload: pick.value, iterations: Number(iters.value) });
      clear(out).append(resultBars(r, t));
    } catch (e) { clear(out); toast(e.message, 'err'); }
    finally { btn.disabled = false; }
  };
  show();
  return card('Run a question on both engines', { sub: 'parameters are drawn from the same seeded random sequence for both; each run is saved to MongoDB' },
    h('div', { class: 'row', style: { marginBottom: '14px' } }, pick, iters, btn), info, out);
}

function resultBars(r, t) {
  const max = Math.max(r.postgres.median_ms, r.mongodb.median_ms);
  const row = (label, x, color) => h('div', { class: 'pct-row', style: { gridTemplateColumns: '92px 1fr 160px' } }, h('span', {}, label),
    h('div', { class: 'bar-meter' }, h('i', { style: { width: `${Math.max(2, 100 * x.median_ms / max)}%`, background: color } })),
    h('span', { class: 'num', style: { textAlign: 'right' } }, `${fmt.ms(x.median_ms)} (p95 ${fmt.ms(x.p95_ms)})`));
  return h('div', { class: 'live-result' }, row('PostgreSQL', r.postgres, t.pg), row('MongoDB', r.mongodb, t.mongo),
    h('p', { class: 'muted small' },
      `${r.winner === 'postgres' ? 'PostgreSQL' : 'MongoDB'} was ${r.speedup}× faster (median of ${r.postgres.n} runs; ~${fmt.num(r.postgres.avg_rows, 0)} rows per call).`));
}

// ------------------------------------------------------------------ throughput, writes, storage
function loadAndStorage(full) {
  const short = (k) => full.workloads[k]?.title || k;
  const tp = Object.entries(full.throughput);
  const wr = full.bulk_insert, up = full.point_updates, st = full.storage, ab = full.index_ablation;
  return h('div', { class: 'grid g2' },
    card(`Throughput, ${tp[0]?.[1].postgres.clients || 8} concurrent clients`, { sub: 'operations per second, 5-second closed loop' }, table([
      { label: 'Question', render: ([k]) => short(k) },
      { label: 'PostgreSQL', align: 'r', render: ([, r]) => fmt.num(r.postgres.ops_per_sec, 0) },
      { label: 'MongoDB', align: 'r', render: ([, r]) => fmt.num(r.mongodb.ops_per_sec, 0) }], tp)),
    card('Single-row updates', { sub: 'one commit or acknowledgement per update; durability has a price' }, table([
      { label: 'Setting', key: 'm' }, { label: 'ops/s', align: 'r', render: r => fmt.num(r.v) }, { label: 'median', align: 'r', render: r => fmt.ms(r.ms) }],
      [{ m: 'PostgreSQL, synchronous commit', v: up.postgres_durable.ops_per_sec, ms: up.postgres_durable.median_ms },
        { m: 'PostgreSQL, asynchronous commit', v: up.postgres_async_commit.ops_per_sec, ms: up.postgres_async_commit.median_ms },
        { m: 'MongoDB, journaled (j: true)', v: up.mongodb_journaled.ops_per_sec, ms: up.mongodb_journaled.median_ms },
        { m: 'MongoDB, default (w: 1)', v: up.mongodb_default.ops_per_sec, ms: up.mongodb_default.median_ms }])),
    card(`Bulk load of ${fmt.num(wr.postgres_copy.rows)} events`, {}, table([
      { label: 'Method', key: 'm' }, { label: 'Rows per second', align: 'r', render: r => fmt.num(r.v) }],
      [{ m: 'PostgreSQL COPY', v: wr.postgres_copy.rows_per_sec }, { m: 'PostgreSQL batched INSERT', v: wr.postgres_insert.rows_per_sec },
        { m: 'MongoDB insert_many', v: wr.mongodb_insert_many.rows_per_sec }])),
    card('What an index is worth', { sub: 'forced full scan ÷ indexed plan' }, table([
      { label: 'Question', render: ([k]) => short(k) },
      { label: 'PostgreSQL', align: 'r', render: ([, v]) => `${fmt.num(v.postgres_full_scan.median_ms / v.postgres_indexed.median_ms, 1)}× faster` },
      { label: 'MongoDB', align: 'r', render: ([, v]) => `${fmt.num(v.mongodb_full_scan.median_ms / v.mongodb_indexed.median_ms, 1)}× faster` }], Object.entries(ab))),
    card('Storage for the same 823,553 events', {}, table([
      { label: '', key: 'k' }, { label: 'PostgreSQL', align: 'r', key: 'p' }, { label: 'MongoDB', align: 'r', key: 'm' }],
      [{ k: 'Data on disk', p: `${st.postgres.table_mb} MB`, m: `${st.mongodb.storage_mb} MB (compressed)` },
        { k: 'Data uncompressed', p: '–', m: `${st.mongodb.data_mb} MB` },
        { k: 'Indexes', p: `${st.postgres.index_mb} MB`, m: `${st.mongodb.index_mb} MB` },
        { k: 'Total', p: `${st.postgres.total_mb} MB`, m: `${st.mongodb.total_mb} MB` }])));
}

// ------------------------------------------------------------------ plans + history
function plansCard(pl) {
  const mongo = (m) => m ? `${fmt.num(m.nReturned)} returned · ${fmt.num(m.totalKeysExamined)} index keys · ${fmt.num(m.totalDocsExamined)} documents examined · ${m.executionTimeMillis} ms server time` : '';
  const stage = (p) => { const out = []; for (let s = p?.winningPlan; s; s = s.inputStage) out.push(s.indexName ? `${s.stage}(${s.indexName})` : s.stage); return out.join(' ← '); };
  const label = (text) => h('small', { class: 'eyebrow', style: { margin: '10px 0 4px' } }, text);
  return card('Why the numbers differ: shots inside the penalty box', { sub: 'x 102–120, y 18–62 · plans captured by the benchmark run' },
    h('div', { class: 'grid g2' },
      h('div', {}, label('PostgreSQL · composite B-tree (type, x, y)'), h('pre', { class: 'code' }, pl.pg_zone_shots || ''),
        label('PostgreSQL · GiST over point(x, y)'), h('pre', { class: 'code' }, pl.pg_zone_spatial || '')),
      h('div', {}, label('MongoDB · compound index {type, loc.0, loc.1}'), h('pre', { class: 'code' }, `${stage(pl.mongo_zone_shots)}\n${mongo(pl.mongo_zone_shots)}`),
        label('MongoDB · 2d geohash index ($geoWithin)'), h('pre', { class: 'code' }, `${stage(pl.mongo_zone_spatial)}\n${mongo(pl.mongo_zone_spatial)}`))),
    h('p', { class: 'muted small' }, 'The 2d index approximates the rectangle with geohash cells, so it examines many more keys than the exact B-tree range and then filters documents: index choice matters more than engine choice.'));
}

function historyCard(history) {
  return h('div', { class: 'grid g2' },
    card('Averages per question', { sub: '$group over the benchmark_runs collection', engine: 'mongo' }, history.summary.length ? table([
      { label: 'Question', key: '_id' }, { label: 'Runs', align: 'r', key: 'runs' },
      { label: 'PostgreSQL', align: 'r', render: r => fmt.ms(r.pg_median) }, { label: 'MongoDB', align: 'r', render: r => fmt.ms(r.mongo_median) }],
    history.summary) : empty('No live runs yet. Use “Run it live”.')),
    card('Latest runs', { sub: 'flexible documents: each run stores both engines’ full timing summary', engine: 'mongo' }, history.runs.length ? table([
      { label: 'When', render: r => fmt.ago(r.ts) }, { label: 'Question', key: 'workload' }, { label: 'By', key: 'user' },
      { label: 'Faster', render: r => winner(r) }], history.runs.slice(0, 10)) : empty('No live runs yet.')));
}
