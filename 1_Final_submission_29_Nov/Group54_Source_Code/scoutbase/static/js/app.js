// Application shell: navigation, hash router, auth, global search, query-trace drawer.
import { api, auth, traceStore } from './api.js';
import { h, clear, fmt, esc, toast, modal, field, spinner, typeahead } from './ui.js';

const NAV = [
  ['Discover', [
    ['#/', '◉', 'Dashboard'],
    ['#/players', '☺', 'Players'],
    ['#/clubs', '⛨', 'Clubs'],
    ['#/market', '€', 'Transfer market'],
  ]],
  ['Build', [
    ['#/squads', '▦', 'Squad builder'],
    ['#/watchlist', '★', 'Watchlist'],
  ]],
  ['Analyse', [
    ['#/matches', '⚽', 'Match centre'],
    ['#/zone', '▭', 'Zone lab'],
    ['#/leaders', '↑', 'Leaderboards'],
    ['#/network', '⇄', 'Six degrees'],
  ]],
  ['Scout', [
    ['#/scouting', '✎', 'Scouting reports'],
  ]],
  ['Engine room', [
    ['#/bench', '⏱', 'Benchmark lab'],
    ['#/admin', '⚙', 'Admin'],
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
  const here = location.hash || '#/';
  for (const [group, items] of NAV) {
    nav.appendChild(h('div', { class: 'group' }, group));
    for (const [href, ico, label] of items) {
      const active = href === '#/' ? here === '#/' || here === '' : here.startsWith(href.replace(/s$/, ''));
      nav.appendChild(h('a', { href, class: active ? 'active' : '' }, h('span', { class: 'ico' }, ico), label));
    }
  }
}

async function route() {
  const hash = location.hash || '#/';
  renderNav();
  document.getElementById('sidebar').classList.remove('open');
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
  const input = h('input', { type: 'search', placeholder: 'Search players and clubs — typos welcome (e.g. "mbape", "barca")',
    'aria-label': 'Search players and clubs' });
  const slot = document.getElementById('global-search');
  slot.appendChild(input);
  typeahead(input, async (q) => {
    const r = await api.get('/api/search', { q });
    return [
      ...r.players.map(p => ({ label: p.name, sub: `${p.position || ''} · ${p.club || ''} · ${fmt.eur(p.market_value_eur)}`, href: `#/player/${p.player_id}` })),
      ...r.clubs.map(c => ({ label: c.name, sub: `Club${c.league_id ? ' · ' + c.league_id : ''}`, href: `#/club/${c.club_id}` })),
    ];
  }, (it) => { location.hash = it.href; input.value = ''; });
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
  document.getElementById('trace-btn').onclick = () => { document.getElementById('drawer').classList.toggle('open'); renderDrawer(); };
  document.getElementById('drawer-close').onclick = () => document.getElementById('drawer').classList.remove('open');
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') document.getElementById('drawer').classList.remove('open'); });
  document.getElementById('menu-btn').onclick = () => document.getElementById('sidebar').classList.toggle('open');
  document.getElementById('theme-toggle').onclick = () => {
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('sb-theme', next); } catch (e) { /* ignore */ }
    route();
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
