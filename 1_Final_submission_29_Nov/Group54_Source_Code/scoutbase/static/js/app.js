// Application shell: navigation, hash router, auth, global search, query-trace drawer.
import { icon } from './icons.js';
import { api, auth, traceStore } from './api.js';
import { h, clear, fmt, esc, toast, modal, field, spinner, typeahead, hideTip } from './ui.js';

const NAV = [
  ['Discover', [
    ['#/', 'overview', 'Overview'],
    ['#/players', 'players', 'Players'],
    ['#/clubs', 'clubs', 'Clubs'],
    ['#/market', 'market', 'Transfer market'],
  ]],
  ['Build', [
    ['#/squads', 'squads', 'Squad builder'],
    ['#/watchlist', 'watchlist', 'Watchlist'],
  ]],
  ['Analyse', [
    ['#/matches', 'matches', 'Match centre'],
    ['#/zone', 'zone', 'Zone lab'],
    ['#/leaders', 'leaders', 'Leaderboards'],
    ['#/network', 'network', 'Six degrees'],
  ]],
  ['Scout', [
    ['#/scouting', 'reports', 'Scouting reports'],
  ]],
  ['Engine room', [
    ['#/bench', 'bench', 'Benchmark lab'],
    ['#/admin', 'admin', 'Admin'],
  ]],
];

const ROUTES = [
  [/^#?\/?$/, 'dashboard'],
  [/^#\/players$/, 'players'],
  [/^#\/player\/(\d+)$/, 'player'],
  [/^#\/sbplayer\/(\d+)$/, 'sbplayer'],
  [/^#\/compare\/([\d,]+)$/, 'compare'],
  [/^#\/clubs$/, 'clubs'],
  [/^#\/club\/(\d+)$/, 'club'],
  [/^#\/market$/, 'market'],
  [/^#\/squads$/, 'squads'],
  [/^#\/squad\/(\d+)$/, 'squad'],
  [/^#\/watchlist$/, 'watchlist'],
  [/^#\/matches$/, 'matches'],
  [/^#\/match\/(\d+)$/, 'match'],
  [/^#\/zone$/, 'zone'],
  [/^#\/leaders$/, 'leaders'],
  [/^#\/network(?:\?.*)?$/, 'network'],
  [/^#\/scouting$/, 'scouting'],
  [/^#\/bench$/, 'bench'],
  [/^#\/admin$/, 'admin'],
];

const view = document.getElementById('view');
let renderToken = 0;

function renderNav() {
  const nav = clear(document.getElementById('nav'));
  const section = (location.hash || '#/').split(/[/?]/)[1] || '';
  const parent = { player: 'players', sbplayer: 'players', compare: 'players', club: 'clubs', squad: 'squads', match: 'matches' };
  const currentHref = '#/' + (parent[section] || section);
  let current = 'Page';
  for (const [group, items] of NAV) {
    const section = h('section', {}, h('h3', {}, group));
    for (const [href, ico, label] of items) {
      const active = href === currentHref;
      if (active) current = label;
      section.append(h('a', { href, 'aria-current': active ? 'page' : null }, icon(ico), label));
    }
    nav.append(section);
  }
  const primary = document.querySelectorAll('.primary-nav a');
  for (const link of primary) {
    if (link.hash === currentHref) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  document.getElementById('menu-btn').classList.toggle('active', ![...primary].some(a => a.hash === currentHref));
  document.title = current + ' · Scoutbase';
}

const toolsMenu = document.getElementById('tools-menu');
async function route() {
  const hash = location.hash || '#/';
  renderNav();
  toolsMenu.close();
  hideTip();
  const match = ROUTES.map(([re, page]) => [hash.match(re), page]).find(([m]) => m);
  const token = ++renderToken;
  clear(view).appendChild(spinner());
  traceStore.reset();
  if (!match) { clear(view).appendChild(h('div', { class: 'empty' }, 'Page not found.')); return; }
  const [m, page] = match;
  try {
    const mod = await import(`./pages/${page}.js`);
    if (token !== renderToken) return;
    const root = h('div');
    await mod.render(root, ...m.slice(1));
    if (token !== renderToken) return;
    clear(view).appendChild(root);
    view.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  } catch (err) {
    console.error(err);
    if (token !== renderToken) return;
    clear(view).appendChild(h('div', { class: 'card' }, h('h2', {}, 'Something went wrong'),
      h('p', { class: 'muted' }, err.message)));
  }
}

// ---------------------------------------------------------------- auth UI
export function loginDialog(message) {
  const user = h('input', { autocomplete: 'username', value: 'manager' });
  const pass = h('input', { type: 'password', autocomplete: 'current-password', placeholder: 'Password' });
  const name = h('input', { placeholder: 'Display name' });
  let mode = 'login';
  const nameField = field('Display name', name);
  nameField.style.display = 'none';
  const toggle = h('a', { class: 'link', href: '#', onclick: (e) => {
    e.preventDefault(); mode = mode === 'login' ? 'register' : 'login';
    nameField.style.display = mode === 'register' ? '' : 'none';
    toggle.textContent = mode === 'login' ? 'Create an account instead' : 'I already have an account';
  } }, 'Create an account instead');
  modal('Sign in to Scoutbase', [
    message ? h('div', { class: 'note' }, message) : null,
    field('Username', user), nameField, field('Password', pass),
    h('div', { class: 'note' }, h('b', {}, 'Demo accounts: '), 'admin · manager · scout — password ',
      h('code', {}, 'Scoutbase2003!'), '. Passwords are checked by a pgcrypto bcrypt function inside PostgreSQL.'),
    toggle,
  ], [{ label: 'Continue', kind: 'primary', onClick: async () => {
    const body = { username: user.value.trim(), password: pass.value };
    if (mode === 'register') body.display_name = name.value.trim() || body.username;
    const session = await api.post(mode === 'login' ? '/api/auth/login' : '/api/auth/register', body);
    auth.set(session);
    toast(`Signed in as ${session.user.display_name} (${session.user.role})`);
  } }]);
}

export function requireLogin(message = 'Please sign in to continue.') {
  if (auth.user) return true;
  loginDialog(message);
  return false;
}

function renderUser() {
  const slot = clear(document.getElementById('user-slot'));
  if (!auth.user) {
    slot.appendChild(h('button', { class: 'btn primary', onclick: () => loginDialog() }, 'Sign in'));
    return;
  }
  slot.appendChild(h('div', { class: 'row tight' },
    h('span', { class: 'pill brand', title: 'Role enforced by the API and by row-level security' },
      `${auth.user.display_name} · ${auth.user.role}`),
    h('button', { class: 'btn ghost sm', onclick: () => { auth.set(null); toast('Signed out'); } }, 'Sign out')));
}

// ---------------------------------------------------------------- global search
function mountSearch() {
  const input = h('input', { type: 'search', 'aria-keyshortcuts': 'Meta+K Control+K',
    'aria-label': 'Search players and clubs' });
  const phone = matchMedia('(max-width: 670px)');
  const setHint = () => { input.placeholder = phone.matches ? 'Search' : 'Search players or clubs'; };
  setHint();
  phone.addEventListener('change', setHint);
  const slot = document.getElementById('global-search');
  slot.appendChild(input);
  const wrap = typeahead(input, async (q) => {
    const r = await api.get('/api/search', { q });
    return [
      ...r.players.map(p => ({ label: p.name, sub: `${p.position || ''} · ${p.club || ''} · ${fmt.eur(p.market_value_eur)}`, href: `#/player/${p.player_id}` })),
      ...r.clubs.map(c => ({ label: c.name, sub: `Club${c.league_id ? ' · ' + c.league_id : ''}`, href: `#/club/${c.club_id}` })),
    ];
  }, (it) => { location.hash = it.href; input.value = ''; });
  wrap.prepend(icon('search', 16));
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  wrap.append(h('kbd', { 'aria-hidden': 'true' }, mac ? '⌘ K' : 'Ctrl K'));
  document.addEventListener('keydown', e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k' && !document.querySelector('.modal, dialog[open], .drawer.open')) {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });
}

// ---------------------------------------------------------------- trace drawer
function highlight(q, engine) {
  const text = esc(q.query);
  if (engine === 'postgres') {
    return text.replace(/\b(SELECT|FROM|WHERE|JOIN|LEFT JOIN|GROUP BY|ORDER BY|LIMIT|WITH|RECURSIVE|UNION ALL|UNION|INSERT INTO|UPDATE|DELETE|RETURNING|OVER|PARTITION BY|WINDOW|LATERAL|HAVING|FILTER|GROUPING SETS|ROLLUP|CUBE|ON CONFLICT|VALUES|SET|AND|OR|AS|CALL|EXISTS|DISTINCT ON|CASE|WHEN|THEN|ELSE|END)\b/g,
      '<span class="kw">$1</span>');
  }
  return text.replace(/(&quot;\$[a-zA-Z]+&quot;)/g, '<span class="op">$1</span>');
}

function renderDrawer() {
  const body = clear(document.getElementById('drawer-body'));
  document.getElementById('trace-count').textContent = traceStore.count();
  if (!traceStore.entries.length) {
    body.appendChild(h('div', { class: 'empty' }, 'No queries yet — interact with the page.'));
    return;
  }
  for (const e of traceStore.entries) {
    for (const q of e.queries) {
      const box = h('div', { class: 'q' },
        h('div', { class: 'req' }, `${e.request} · HTTP ${e.status} · ${fmt.ms(e.ms)} round-trip`),
        h('div', { class: 'q-head' },
          h('span', { class: `engine ${q.engine === 'postgres' ? 'pg' : 'mongo'}` }, q.engine === 'postgres' ? 'PostgreSQL' : 'MongoDB'),
          h('b', {}, q.label),
          h('span', { class: 'ms' }, `${fmt.ms(q.ms)}${q.rows !== null && q.rows !== undefined ? ` · ${fmt.num(q.rows)} ${q.engine === 'postgres' ? 'rows' : 'docs'}` : ''}`)),
        h('div', { class: 'code', html: highlight(q, q.engine) + (q.params ? `\n\n<span class="muted">params: ${esc(JSON.stringify(q.params))}</span>` : '') }));
      body.appendChild(box);
    }
  }
}

function initChrome() {
  document.querySelector('.skip-link').onclick = e => { e.preventDefault(); view.focus(); };
  const drawer = document.getElementById('drawer');
  const trace = document.getElementById('trace-btn');
  function setTrace(open) {
    drawer.inert = !open;
    drawer.classList.toggle('open', open);
    trace.setAttribute('aria-expanded', String(open));
    if (open) { renderDrawer(); document.getElementById('drawer-close').focus(); }
    else trace.focus();
  }
  trace.prepend(icon('layers', 17));
  trace.onclick = () => setTrace(drawer.inert);
  document.getElementById('drawer-close').onclick = () => setTrace(false);
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (!drawer.inert) setTrace(false);
  });
  const menu = document.getElementById('menu-btn');
  menu.prepend(icon('overview', 15));
  menu.onclick = () => toolsMenu.showModal();
  const close = document.getElementById('nav-close');
  close.append(icon('close'));
  close.onclick = () => toolsMenu.close();
  toolsMenu.addEventListener('click', e => {
    if (e.target.closest('a')) toolsMenu.close();
    if (e.target === toolsMenu) {
      const bounds = toolsMenu.getBoundingClientRect();
      if (e.clientX < bounds.left || e.clientX > bounds.right || e.clientY < bounds.top || e.clientY > bounds.bottom) toolsMenu.close();
    }
  });

  const toggle = document.getElementById('theme-toggle');
  const showTheme = () => toggle.replaceChildren(icon('theme', 16),
    document.documentElement.dataset.theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode');
  showTheme();
  toggle.onclick = () => {
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('sb-theme', next); } catch (e) { /* ignore */ }
    showTheme();
    if (!view.querySelector('.dashboard, .player-filters')) route();
  };
  traceStore.listeners.add(() => {
    document.getElementById('trace-count').textContent = traceStore.count();
    if (document.getElementById('drawer').classList.contains('open')) renderDrawer();
  });
  api.get('/api/meta').then(m => {
    document.getElementById('asof').innerHTML =
      `Transfermarkt data as of <b>${esc(fmt.date(m.data_as_of))}</b><br>PostgreSQL ${esc(m.postgres.version)} · MongoDB ${esc(m.mongodb.version)}`;
  }).catch(() => { document.getElementById('asof').textContent = 'API unreachable - is the server running?'; });
}

window.addEventListener('hashchange', route);
window.addEventListener('auth-changed', () => { renderUser(); route(); });
initChrome();
mountSearch();
renderUser();
route();
