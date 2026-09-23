import { api, auth } from '../api.js';
import { h, clear, fmt, card, table, pageHead, spinner, empty, toast } from '../ui.js';
import { theme, chartBox } from '../charts.js';
import { requireLogin } from '../app.js';

export async function render(root) {
  const [workloads, full, history] = await Promise.all([api.get('/api/bench/workloads'), api.get('/api/bench/results'), api.get('/api/bench/history')]);
  const t = theme();
  root.append(pageHead('Benchmark lab', 'The same question, on the same data, with the same random parameters - once in PostgreSQL and once in MongoDB. Run a workload live below, or read the full benchmark produced by python -m benchmarks.run.'));

  // ------------------------------------------------ live runs
  const grid = h('div', { class: 'grid g2' });
  for (const w of workloads) {
    const out = h('div');
    const iters = h('select', {}, [10, 20, 40, 80].map(n => h('option', { value: n, selected: n === Math.min(20, w.default_iterations) }, `${n} runs`)));
    const btn = h('button', { class: 'btn primary sm' }, '▶ Run');
    btn.onclick = async () => {
      if (!requireLogin('Sign in to run live benchmarks.')) return;
      btn.disabled = true;
      clear(out).append(spinner());
      try {
        const r = await api.post('/api/bench/run', { workload: w.key, iterations: Number(iters.value) });
        clear(out).append(resultBars(r, t));
      } catch (e) { clear(out); toast(e.message, 'err'); }
      finally { btn.disabled = false; }
    };
    grid.append(card(w.title, { sub: w.question, engine: 'both', right: h('div', { class: 'row tight' }, iters, btn) },
      h('details', {}, h('summary', { class: 'muted', style: { cursor: 'pointer', fontSize: '12.5px' } }, 'Show both queries'),
        h('div', { class: 'muted', style: { fontSize: '11.5px', margin: '8px 0 4px' } }, 'PostgreSQL'), h('pre', { class: 'code' }, w.sql),
        h('div', { class: 'muted', style: { fontSize: '11.5px', margin: '8px 0 4px' } }, 'MongoDB'), h('pre', { class: 'code' }, w.mql)),
      out));
  }
  root.append(h('h2', { style: { margin: '6px 0 12px' } }, 'Run live'), grid);

  // ------------------------------------------------ full CLI results
  root.append(h('h2', { style: { margin: '26px 0 12px' } }, 'Full benchmark report'));
  if (!full) {
    root.append(h('div', { class: 'note' }, 'No full results yet. Run ', h('code', {}, 'python -m benchmarks.run'), ' in the project folder (about 4 minutes).'));
  } else {
    const env = full.environment;
    root.append(h('div', { class: 'note', style: { marginBottom: '16px' } },
      h('b', {}, 'Environment: '), `PostgreSQL ${env.postgres} (shared_buffers ${env.pg_shared_buffers}) · MongoDB ${env.mongodb}${env.mongo_cache_gb ? ` (WiredTiger cache ${env.mongo_cache_gb} GB)` : ''} · ${env.cpus} CPUs · ${env.ram_gb} GB RAM · Python ${env.python} · ${fmt.date(env.timestamp)}. `,
      'Both caches warmed before timing; median of N runs after 3 further warm-ups; client-side timing includes fetching every row/document.'));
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
    const short = (k) => full.workloads[k].title;
    const eng = (r) => h('span', { class: `engine ${r.winner === 'postgres' ? 'pg' : 'mongo'}` }, `${r.winner === 'postgres' ? 'PostgreSQL' : 'MongoDB'} ×${r.speedup}`);
    root.append(card('Median latency per workload', { sub: 'log scale - lower is faster', engine: 'both' }, wrap),
      h('div', { style: { height: '16px' } }),
      card('Results table', { sub: 'median and 95th percentile per operation', engine: 'both' }, table([
        { label: 'Workload', render: ([k]) => short(k) },
        { label: 'PostgreSQL median', align: 'r', render: ([, r]) => fmt.ms(r.postgres.median_ms) },
        { label: 'PostgreSQL p95', align: 'r', render: ([, r]) => fmt.ms(r.postgres.p95_ms) },
        { label: 'MongoDB median', align: 'r', render: ([, r]) => fmt.ms(r.mongodb.median_ms) },
        { label: 'MongoDB p95', align: 'r', render: ([, r]) => fmt.ms(r.mongodb.p95_ms) },
        { label: 'Rows per call', align: 'r', render: ([, r]) => fmt.num(r.postgres.avg_rows, 0) },
        { label: 'Faster', render: ([, r]) => eng(r) },
      ], reads)));

    const tp = Object.entries(full.throughput);
    const wr = full.bulk_insert, up = full.point_updates, st = full.storage, ab = full.index_ablation;
    const gap = () => h('div', { style: { height: '16px' } });
    root.append(gap(), h('div', { class: 'grid g2' },
      card(`Throughput, ${tp[0]?.[1].postgres.clients || 8} concurrent clients`, { sub: 'one OS process per client, 5 s closed loop', engine: 'both' }, table([
        { label: 'Workload', render: ([k]) => short(k) },
        { label: 'PG ops/s', align: 'r', render: ([, r]) => fmt.num(r.postgres.ops_per_sec, 0) },
        { label: 'Mongo ops/s', align: 'r', render: ([, r]) => fmt.num(r.mongodb.ops_per_sec, 0) }], tp)),
      card('Single-row updates (durability matters)', { sub: 'one commit / acknowledgement per update', engine: 'both' }, table([
        { label: 'Setting', key: 'm' }, { label: 'ops/s', align: 'r', render: r => fmt.num(r.v) }, { label: 'median', align: 'r', render: r => fmt.ms(r.ms) }],
        [{ m: 'PG synchronous_commit = on', v: up.postgres_durable.ops_per_sec, ms: up.postgres_durable.median_ms },
          { m: 'PG synchronous_commit = off', v: up.postgres_async_commit.ops_per_sec, ms: up.postgres_async_commit.median_ms },
          { m: 'Mongo w:1, j:true', v: up.mongodb_journaled.ops_per_sec, ms: up.mongodb_journaled.median_ms },
          { m: 'Mongo w:1 (default)', v: up.mongodb_default.ops_per_sec, ms: up.mongodb_default.median_ms }]))),
      gap(), h('div', { class: 'grid g2' },
      card(`Bulk load (${fmt.num(wr.postgres_copy.rows)} events)`, { engine: 'both' }, table([
        { label: 'Method', key: 'm' }, { label: 'Rows / second', align: 'r', render: r => fmt.num(r.v) }],
        [{ m: 'PostgreSQL COPY', v: wr.postgres_copy.rows_per_sec }, { m: 'PostgreSQL batched INSERT', v: wr.postgres_insert.rows_per_sec },
          { m: 'MongoDB insert_many', v: wr.mongodb_insert_many.rows_per_sec }])),
      card('Index ablation', { sub: 'forced full scans vs indexed plans', engine: 'both' }, table([
        { label: 'Query', render: ([k]) => full.workloads[k]?.title || k },
        { label: 'PG speed-up', align: 'r', render: ([, v]) => `${fmt.num(v.postgres_full_scan.median_ms / v.postgres_indexed.median_ms, 1)}×` },
        { label: 'Mongo speed-up', align: 'r', render: ([, v]) => `${fmt.num(v.mongodb_full_scan.median_ms / v.mongodb_indexed.median_ms, 1)}×` }], Object.entries(ab)))),
      gap(), h('div', { class: 'grid g2' },
      card('Storage for the same 823,553 events', { engine: 'both' }, table([
        { label: '', key: 'k' }, { label: 'PostgreSQL', align: 'r', key: 'p' }, { label: 'MongoDB', align: 'r', key: 'm' }],
        [{ k: 'Data (on disk)', p: `${st.postgres.table_mb} MB`, m: `${st.mongodb.storage_mb} MB (compressed)` },
          { k: 'Uncompressed data', p: '–', m: `${st.mongodb.data_mb} MB` },
          { k: 'Indexes', p: `${st.postgres.index_mb} MB`, m: `${st.mongodb.index_mb} MB` },
          { k: 'Total', p: `${st.postgres.total_mb} MB`, m: `${st.mongodb.total_mb} MB` }])),
      card('Recent live runs', { sub: 'stored in MongoDB (benchmark_runs)', engine: 'mongo' }, history.summary.length ? table([
        { label: 'Workload', key: '_id' }, { label: 'Runs', align: 'r', key: 'runs' },
        { label: 'PG avg median', align: 'r', render: r => fmt.ms(r.pg_median) }, { label: 'Mongo avg median', align: 'r', render: r => fmt.ms(r.mongo_median) }],
        history.summary) : empty('No live runs yet.'))));
    if (full.plans) root.append(h('div', { style: { height: '16px' } }), plansCard(full.plans));
  }
}

function plansCard(pl) {
  const mongo = (m) => m ? `${fmt.num(m.nReturned)} returned · ${fmt.num(m.totalKeysExamined)} index keys · ${fmt.num(m.totalDocsExamined)} documents examined · ${m.executionTimeMillis} ms server time` : '';
  const stage = (p) => { const out = []; for (let s = p?.winningPlan; s; s = s.inputStage) out.push(s.indexName ? `${s.stage}(${s.indexName})` : s.stage); return out.join(' ← '); };
  return card('Why the numbers differ: query plans for the penalty-box rectangle', { sub: 'x 102-120, y 18-62 - captured by the benchmark run', engine: 'both' },
    h('div', { class: 'grid g2' },
      h('div', {}, h('div', { class: 'muted', style: { fontSize: '12px', marginBottom: '4px' } }, 'PostgreSQL - composite B-tree (type, x, y)'), h('pre', { class: 'code' }, pl.pg_zone_shots || ''),
        h('div', { class: 'muted', style: { fontSize: '12px', margin: '10px 0 4px' } }, 'PostgreSQL - GiST over point(x, y)'), h('pre', { class: 'code' }, pl.pg_zone_spatial || '')),
      h('div', {}, h('div', { class: 'muted', style: { fontSize: '12px', marginBottom: '4px' } }, 'MongoDB - compound index {type, loc.0, loc.1}'),
        h('pre', { class: 'code' }, `${stage(pl.mongo_zone_shots)}\n${mongo(pl.mongo_zone_shots)}`),
        h('div', { class: 'muted', style: { fontSize: '12px', margin: '10px 0 4px' } }, 'MongoDB - 2d geohash index'),
        h('pre', { class: 'code' }, `${stage(pl.mongo_zone_spatial)}\n${mongo(pl.mongo_zone_spatial)}`),
        h('p', { class: 'muted', style: { fontSize: '12px' } }, 'The 2d index approximates the rectangle with geohash cells, so it examines many more keys than the exact B-tree range and then filters documents - index choice matters more than engine choice.'))));
}

function resultBars(r, t) {
  const max = Math.max(r.postgres.median_ms, r.mongodb.median_ms);
  const row = (label, x, color) => h('div', { class: 'pct-row', style: { gridTemplateColumns: '92px 1fr 150px' } }, h('span', {}, label),
    h('div', { class: 'bar-meter' }, h('i', { style: { width: `${Math.max(2, 100 * x.median_ms / max)}%`, background: color } })),
    h('span', { class: 'num', style: { textAlign: 'right' } }, `${fmt.ms(x.median_ms)} (p95 ${fmt.ms(x.p95_ms)})`));
  return h('div', { style: { marginTop: '10px' } }, row('PostgreSQL', r.postgres, t.pg), row('MongoDB', r.mongodb, t.mongo),
    h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '6px' } },
      `${r.winner === 'postgres' ? 'PostgreSQL' : 'MongoDB'} was ${r.speedup}× faster (median of ${r.postgres.n} runs; ~${fmt.num(r.postgres.avg_rows, 0)} rows per call).`));
}
