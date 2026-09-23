// Small DOM toolkit + shared components (no framework).

export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'html') el.innerHTML = v;
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  append(el, kids);
  return el;
}

export function append(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    el.appendChild(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}

export const svgNS = 'http://www.w3.org/2000/svg';
export function s(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(svgNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined) continue;
    if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else el.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k) el.appendChild(k instanceof Node ? k : document.createTextNode(String(k)));
  return el;
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

// ------------------------------------------------------------------ formatters
export const fmt = {
  eur(v, short = true) {
    if (v === null || v === undefined || v === '') return '–';
    v = Number(v);
    if (!short) return '€' + v.toLocaleString('en-GB');
    const a = Math.abs(v), sign = v < 0 ? '-' : '';
    if (a >= 1e9) return `${sign}€${(a / 1e9).toFixed(a >= 1e10 ? 1 : 2).replace(/\.?0+$/, '')}bn`;
    if (a >= 1e6) return `${sign}€${(a / 1e6).toFixed(a >= 1e8 ? 0 : 1).replace(/\.0$/, '')}m`;
    if (a >= 1e3) return `${sign}€${Math.round(a / 1e3)}k`;
    return `${sign}€${a}`;
  },
  num(v, d = 0) {
    if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '–';
    return Number(v).toLocaleString('en-GB', { minimumFractionDigits: d, maximumFractionDigits: d });
  },
  compact(v) {
    if (v === null || v === undefined) return '–';
    const a = Math.abs(v);
    if (a >= 1e6) return (v / 1e6).toFixed(a >= 1e7 ? 1 : 2).replace(/\.?0+$/, '') + 'M';
    if (a >= 1e3) return (v / 1e3).toFixed(a >= 1e4 ? 0 : 1).replace(/\.0$/, '') + 'K';
    return String(v);
  },
  date(v) {
    if (!v) return '–';
    const d = new Date(v);
    return Number.isNaN(d) ? v : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  },
  ago(v) {
    const sec = (Date.now() - new Date(v).getTime()) / 1000;
    if (sec < 60) return 'just now';
    if (sec < 3600) return `${Math.floor(sec / 60)} min ago`;
    if (sec < 86400) return `${Math.floor(sec / 3600)} h ago`;
    return `${Math.floor(sec / 86400)} d ago`;
  },
  season(y) { return y ? `${y}/${String((Number(y) + 1) % 100).padStart(2, '0')}` : '–'; },
  pct(v, d = 0) { return v === null || v === undefined ? '–' : `${(Number(v) * 100).toFixed(d)}%`; },
  ms(v) { return v === null || v === undefined ? '–' : (v < 10 ? `${Number(v).toFixed(2)} ms` : `${Math.round(v)} ms`); },
};

export function initials(name = '') {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0]).join('').toUpperCase();
}

// ------------------------------------------------------------------ components
export function engine(kind, text) {
  const label = text || { pg: 'PostgreSQL', mongo: 'MongoDB', both: 'PostgreSQL + MongoDB' }[kind];
  return h('span', { class: `engine ${kind}`, title: `Served by ${label}` }, label);
}

export function card(title, opts = {}, ...body) {
  const head = title || opts.engine || opts.right
    ? h('div', { class: 'card-head' },
        h('div', { class: 'title' }, title && h('h3', {}, title), opts.sub && h('div', { class: 'sub' }, opts.sub)),
        h('div', { class: 'right' }, opts.right || null, opts.engine ? engine(opts.engine) : null))
    : null;
  return h('div', { class: `card ${opts.class || ''}`, style: opts.style }, head, ...body);
}

export function tile(label, value, sub, eng) {
  return h('div', { class: 'tile' },
    h('div', { class: 'label' }, eng ? h('span', { class: `dot ${eng}` }) : null, label),
    h('div', { class: 'value', title: String(value) }, value),
    sub ? h('div', { class: 'sub' }, sub) : null);
}

export function rating(r) {
  if (r === null || r === undefined) return h('span', { class: 'rating' }, '–');
  const cls = r >= 90 ? 'elite' : r >= 82 ? 'top' : '';
  return h('span', { class: `rating ${cls}`, title: 'Scoutbase Rating (SQL materialised view)' }, r);
}

export function avatar(name, url, large = false) {
  const el = h('div', { class: `avatar ${large ? 'lg' : ''}` }, initials(name));
  if (url && !/default/.test(url)) {
    const img = h('img', { src: url, alt: '', loading: 'lazy', referrerpolicy: 'no-referrer' });
    img.onload = () => { clear(el); el.appendChild(img); };
  }
  return el;
}

export function spinner() { return h('div', { class: 'loading' }, h('div', { class: 'spinner' })); }
export function empty(msg) { return h('div', { class: 'empty' }, msg); }

export function table(columns, rows, opts = {}) {
  const thead = h('thead', {}, h('tr', {}, columns.map(c => h('th', { class: c.align || '' , title: c.title || null}, c.label))));
  const tbody = h('tbody', {}, rows.map((r, i) => h('tr', {
    class: opts.onRowClick ? 'click' : '',
    onclick: opts.onRowClick ? () => opts.onRowClick(r, i) : null,
  }, columns.map(c => {
    const v = c.render ? c.render(r, i) : r[c.key];
    return h('td', { class: c.align || '' }, v === null || v === undefined || v === '' ? '–' : v);
  }))));
  const t = h('table', {}, thead, tbody);
  return h('div', { class: 'table-wrap' }, rows.length ? t : empty(opts.empty || 'Nothing to show.'));
}

export function tabs(items, active, onChange) {
  const bar = h('div', { class: 'tabs', role: 'tablist' });
  const set = (key) => {
    for (const b of bar.children) b.classList.toggle('active', b.dataset.key === key);
    onChange(key);
  };
  for (const it of items) {
    bar.appendChild(h('button', { type: 'button', role: 'tab', dataset: { key: it.key },
      class: it.key === active ? 'active' : '', onclick: () => set(it.key) }, it.label));
  }
  return { el: bar, set };
}

export function seg(options, active, onChange) {
  const el = h('div', { class: 'seg' });
  for (const [key, label] of options) {
    el.appendChild(h('button', { type: 'button', class: key === active ? 'active' : '', onclick: (e) => {
      for (const b of el.children) b.classList.remove('active');
      e.currentTarget.classList.add('active');
      onChange(key);
    } }, label));
  }
  return el;
}

export function toast(message, kind = 'ok', title = null) {
  const el = h('div', { class: `toast ${kind}` }, title ? h('b', {}, title) : null, message);
  document.getElementById('toasts').appendChild(el);
  setTimeout(() => el.remove(), kind === 'err' ? 7000 : 4000);
}

export function modal(title, body, actions = []) {
  const root = document.getElementById('modal-root');
  const close = () => { clear(root); document.removeEventListener('keydown', onKey); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  const bg = h('div', { class: 'modal-bg', onclick: (e) => { if (e.target === bg) close(); } },
    h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
      h('div', { class: 'modal-head' }, h('h2', {}, title), h('button', { class: 'icon-btn', onclick: close, 'aria-label': 'Close' }, '✕')),
      h('div', { class: 'modal-body' }, body),
      actions.length ? h('div', { class: 'modal-foot' }, actions.map(a => h('button', {
        class: `btn ${a.kind || ''}`, type: 'button', onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true;
          try { const keep = await a.onClick(close); if (keep !== true) close(); }
          catch (err) { toast(err.message, 'err', 'Could not save'); }
          finally { btn.disabled = false; }
        } }, a.label))) : null));
  clear(root).appendChild(bg);
  const first = bg.querySelector('input, select, textarea');
  if (first) first.focus();
  return close;
}

export function field(label, input) { return h('label', { class: 'field' }, label, input); }

let tipEl = null;
export function tooltip(evt, html) {
  if (!tipEl) { tipEl = h('div', { class: 'tooltip' }); document.body.appendChild(tipEl); }
  if (!html) { tipEl.style.display = 'none'; return; }
  tipEl.innerHTML = html;
  tipEl.style.display = 'block';
  const x = Math.min(evt.clientX + 14, window.innerWidth - tipEl.offsetWidth - 8);
  const y = Math.min(evt.clientY + 14, window.innerHeight - tipEl.offsetHeight - 8);
  tipEl.style.left = `${x}px`;
  tipEl.style.top = `${y}px`;
}
export const hideTip = () => tooltip(null, null);

export function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// debounce helper for search boxes
export function debounce(fn, ms = 250) {
  let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

// generic typeahead bound to an input: fetcher(q) -> [{label, sub, value}]
export function typeahead(input, fetcher, onPick) {
  const wrap = h('div', { class: 'search', style: { width: '100%' } });
  input.parentNode ? input.parentNode.replaceChild(wrap, input) : null;
  wrap.appendChild(input);
  let box = null, items = [], idx = -1;
  const closeBox = () => { if (box) box.remove(); box = null; idx = -1; };
  const render = () => {
    closeBox();
    if (!items.length) return;
    box = h('div', { class: 'suggest' }, items.map((it, i) => h('div', {
      class: `item ${i === idx ? 'active' : ''}`, onmousedown: (e) => { e.preventDefault(); pick(it); } },
      h('span', {}, it.label), it.sub ? h('small', {}, it.sub) : null)));
    wrap.appendChild(box);
  };
  const pick = (it) => { closeBox(); onPick(it); };
  const run = debounce(async () => {
    const q = input.value.trim();
    if (q.length < 2) { items = []; closeBox(); return; }
    try { items = await fetcher(q); idx = -1; render(); } catch (e) { /* ignore */ }
  }, 220);
  input.addEventListener('input', run);
  input.addEventListener('blur', () => setTimeout(closeBox, 120));
  input.addEventListener('keydown', (e) => {
    if (!box) return;
    if (e.key === 'ArrowDown') { idx = Math.min(items.length - 1, idx + 1); render(); e.preventDefault(); }
    if (e.key === 'ArrowUp') { idx = Math.max(0, idx - 1); render(); e.preventDefault(); }
    if (e.key === 'Enter' && idx >= 0) { pick(items[idx]); e.preventDefault(); }
    if (e.key === 'Escape') closeBox();
  });
  return wrap;
}

export function pageHead(title, desc, ...actions) {
  return h('div', { class: 'page-head' },
    h('div', {}, h('h1', {}, title), desc ? h('p', {}, desc) : null),
    actions.length ? h('div', { class: 'actions' }, actions) : null);
}

export function linkPlayer(id, name) { return h('a', { class: 'link', href: `#/player/${id}` }, name); }
export function linkClub(id, name) { return id ? h('a', { class: 'link', href: `#/club/${id}` }, name) : (name || '–'); }
