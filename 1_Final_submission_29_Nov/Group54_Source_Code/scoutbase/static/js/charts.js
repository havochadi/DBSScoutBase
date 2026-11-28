// Chart.js wrappers that read colours from the CSS theme tokens.
import { fmt } from './ui.js';

const Chart = window.Chart;

export function theme() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n) => cs.getPropertyValue(n).trim();
  return {
    text: v('--text'), text2: v('--text-2'), muted: v('--muted'), grid: v('--grid'), line: v('--line'),
    surface: v('--surface'), pg: v('--pg'), mongo: v('--mongo'), brand: v('--brand'),
    good: v('--good'), bad: v('--bad'), warn: v('--warn'),
    // validated categorical order (slots 1-4) for multi-series charts
    series: [v('--pg'), v('--mongo'), '#1baf7a', '#eda100'],
  };
}

function base(t, extra = {}) {
  Chart.defaults.font.family = 'Inter, system-ui, sans-serif';
  Chart.defaults.font.size = 11.5;
  Chart.defaults.color = t.muted;
  return {
    responsive: true, maintainAspectRatio: false, animation: matchMedia('(prefers-reduced-motion: reduce)').matches ? false : { duration: 250 },
    interaction: { mode: 'nearest', intersect: false },
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: t.surface, titleColor: t.text, bodyColor: t.text2, borderColor: t.line, borderWidth: 1,
        padding: 10, cornerRadius: 8, displayColors: true, boxPadding: 4,
      },
    },
    ...extra,
  };
}

function mount(canvas, config) {
  const prev = Chart.getChart(canvas);
  if (prev) prev.destroy();
  return new Chart(canvas, config);
}

const axis = (t, extra = {}) => ({
  grid: { color: t.grid, drawTicks: false }, border: { display: false },
  ticks: { color: t.muted, padding: 6 }, ...extra,
});

/** Time series on a linear x-axis (epoch ms) - no date adapter needed. */
export function lineTime(canvas, series, { yFormat = fmt.eur, stepped = false, markers = [] } = {}) {
  const t = theme();
  const datasets = series.map((s, i) => ({
    label: s.label, data: s.points, borderColor: s.color || t.series[i], backgroundColor: (s.color || t.series[i]) + '1a',
    borderWidth: 2, pointRadius: s.points.length > 60 ? 0 : 3, pointHoverRadius: 5, tension: stepped ? 0 : .15,
    stepped: stepped ? 'after' : false, fill: s.fill || false,
  }));
  if (markers.length) {
    datasets.push({ type: 'scatter', label: 'Transfers', data: markers, pointStyle: 'triangle', pointRadius: 7,
      pointHoverRadius: 9, backgroundColor: t.brand, borderColor: t.surface, borderWidth: 2 });
  }
  return mount(canvas, {
    type: 'line', data: { datasets },
    options: base(t, {
      parsing: false,
      scales: {
        x: axis(t, { type: 'linear', ticks: { color: t.muted, maxTicksLimit: 8,
          callback: (v) => new Date(v).getFullYear() } }),
        y: axis(t, { beginAtZero: true, ticks: { color: t.muted, callback: (v) => yFormat(v) } }),
      },
      plugins: {
        ...base(t).plugins,
        legend: { display: series.length > 1, position: 'top', align: 'end', labels: { color: t.text2, boxWidth: 10, boxHeight: 10 } },
        tooltip: { ...base(t).plugins.tooltip, callbacks: {
          title: (items) => fmt.date(items[0].parsed.x),
          label: (item) => item.raw.label || `${item.dataset.label}: ${yFormat(item.parsed.y)}`,
        } },
      },
    }),
  });
}

export function bars(canvas, labels, datasets, { horizontal = false, yFormat = (v) => v, stacked = false,
  legend = null, onClick = null, colors = null, autoSkip = false } = {}) {
  const t = theme();
  const ds = datasets.map((d, i) => ({
    label: d.label, data: d.data,
    backgroundColor: d.colors || d.color || (colors ? colors[i] : t.series[i]),
    borderRadius: 4, borderSkipped: 'start', maxBarThickness: 24, categoryPercentage: .7, barPercentage: .9,
  }));
  const valueAxis = axis(t, { beginAtZero: true, stacked, ticks: { color: t.muted, callback: (v) => yFormat(v) } });
  const catAxis = axis(t, { stacked, grid: { display: false },
    ticks: { color: t.text2, autoSkip, maxRotation: autoSkip ? 0 : 50, maxTicksLimit: autoSkip ? 9 : undefined } });
  return mount(canvas, {
    type: 'bar', data: { labels, datasets: ds },
    options: base(t, {
      indexAxis: horizontal ? 'y' : 'x',
      interaction: { mode: 'index', intersect: false },
      scales: horizontal ? { x: valueAxis, y: catAxis } : { x: catAxis, y: valueAxis },
      onClick: onClick ? (evt, els) => { if (els.length) onClick(els[0].index); } : undefined,
      plugins: {
        ...base(t).plugins,
        legend: { display: legend ?? datasets.length > 1, position: 'top', align: 'end',
          labels: { color: t.text2, boxWidth: 10, boxHeight: 10 } },
        tooltip: { ...base(t).plugins.tooltip, callbacks: { label: (it) => `${it.dataset.label}: ${yFormat(it.parsed[horizontal ? 'x' : 'y'])}` } },
      },
    }),
  });
}

export function radar(canvas, labels, datasets) {
  const t = theme();
  return mount(canvas, {
    type: 'radar',
    data: { labels, datasets: datasets.map((d, i) => ({
      label: d.label, data: d.data, borderColor: t.series[i], backgroundColor: t.series[i] + '22',
      borderWidth: 2, pointRadius: 3, pointBackgroundColor: t.series[i],
    })) },
    options: base(t, {
      interaction: { mode: 'nearest', intersect: true },
      scales: { r: { min: 0, max: 100, ticks: { display: false, stepSize: 25 }, grid: { color: t.grid },
        angleLines: { color: t.grid }, pointLabels: { color: t.text2, font: { size: 11 } } } },
      plugins: { ...base(t).plugins, legend: { display: datasets.length > 1, labels: { color: t.text2, boxWidth: 10 } },
        tooltip: { ...base(t).plugins.tooltip, callbacks: { label: (it) => `${it.dataset.label}: ${it.parsed.r}th percentile` } } },
    }),
  });
}

export function lines(canvas, labels, series, { yFormat = (v) => v, xTitle = null, logY = false } = {}) {
  const t = theme();
  return mount(canvas, {
    type: 'line',
    data: { labels, datasets: series.map((s, i) => ({
      label: s.label, data: s.data, borderColor: s.color || t.series[i], backgroundColor: s.color || t.series[i],
      borderWidth: 2, pointRadius: 0, pointHoverRadius: 5, tension: .25, stepped: s.stepped ? 'after' : false,
    })) },
    options: base(t, {
      interaction: { mode: 'index', intersect: false },
      scales: {
        x: axis(t, { grid: { display: false }, title: xTitle ? { display: true, text: xTitle, color: t.muted } : undefined }),
        y: axis(t, logY ? { type: 'logarithmic', ticks: { color: t.muted, callback: (v) => (Math.log10(v) % 1 === 0 ? yFormat(v) : '') } }
          : { beginAtZero: true, ticks: { color: t.muted, callback: (v) => yFormat(v) } }),
      },
      plugins: { ...base(t).plugins,
        legend: { display: series.length > 1, position: 'top', align: 'end', labels: { color: t.text2, boxWidth: 10, boxHeight: 10 } },
        tooltip: { ...base(t).plugins.tooltip, callbacks: { label: (it) => `${it.dataset.label}: ${yFormat(it.parsed.y)}` } } },
    }),
  });
}

export function chartBox(height = 260) {
  const wrap = document.createElement('div');
  wrap.className = 'chart';
  wrap.style.height = `${height}px`;
  const canvas = document.createElement('canvas');
  wrap.appendChild(canvas);
  return { wrap, canvas };
}

/** Scatter of points {x, y, label, r?}; `band` shades an x-range (e.g. peak years 24-29). */
export function scatter(canvas, datasets, { xTitle = null, yTitle = null, yFormat = (v) => v, xFormat = (v) => v,
  band = null, onClick = null } = {}) {
  const t = theme();
  const bandPlugin = {
    id: 'band',
    beforeDatasetsDraw(chart) {
      if (!band) return;
      const { ctx, chartArea, scales: { x } } = chart;
      const x0 = x.getPixelForValue(band.from), x1 = x.getPixelForValue(band.to);
      ctx.save();
      ctx.fillStyle = t.brand + '1f';
      ctx.fillRect(x0, chartArea.top, x1 - x0, chartArea.bottom - chartArea.top);
      ctx.fillStyle = t.muted;
      ctx.font = '11px Inter, system-ui, sans-serif';
      ctx.fillText(band.label || '', x0 + 6, chartArea.top + 14);
      ctx.restore();
    },
  };
  return mount(canvas, {
    type: 'scatter',
    data: { datasets: datasets.map((d, i) => ({
      label: d.label, data: d.points, backgroundColor: (d.color || t.series[i]) + 'cc', borderColor: d.color || t.series[i],
      pointRadius: d.points.map(p => p.r || 5), pointHoverRadius: 8,
    })) },
    plugins: [bandPlugin],
    options: base(t, {
      interaction: { mode: 'nearest', intersect: true },
      onClick: onClick ? (evt, els) => { if (els.length) onClick(datasets[els[0].datasetIndex].points[els[0].index]); } : undefined,
      scales: {
        x: axis(t, { title: xTitle ? { display: true, text: xTitle, color: t.muted } : undefined,
          ticks: { color: t.muted, callback: (v) => xFormat(v) } }),
        y: axis(t, { beginAtZero: true, title: yTitle ? { display: true, text: yTitle, color: t.muted } : undefined,
          ticks: { color: t.muted, callback: (v) => yFormat(v) } }),
      },
      plugins: { ...base(t).plugins,
        legend: { display: datasets.length > 1, position: 'top', align: 'end', labels: { color: t.text2, boxWidth: 10, boxHeight: 10 } },
        tooltip: { ...base(t).plugins.tooltip, callbacks: { label: (it) => it.raw.label || `${xFormat(it.parsed.x)}, ${yFormat(it.parsed.y)}` } } },
    }),
  });
}
