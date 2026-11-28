// Application shell: navigation, hash router, auth, global search, query-trace drawer.
import { icon } from './icons.js';
import { api, auth, traceStore } from './api.js';
import { h, clear, fmt, esc, toast, modal, field, spinner, typeahead, hideTip } from './ui.js';

const Q = '(?:\\?.*)?$';
const ROUTES = [
  [/^#?\/?$/, 'dashboard'],
  [new RegExp('^#\\/squad' + Q), 'squadaudit'],
  [new RegExp('^#\\/recruit' + Q), 'recruit'],
  [/^#\/shortlist$/, 'shortlist'],
  [/^#\/plans$/, 'plans'],
  [/^#\/plan\/(\d+)$/, 'plan'],
  [/^#\/scouting$/, 'scouting'],
  [/^#\/player\/(\d+)$/, 'player'],
  [/^#\/compare\/([\d,]+)$/, 'compare'],
  [new RegExp('^#\\/ai' + Q), 'ai'],
  [/^#\/bench$/, 'bench'],
  [/^#\/admin$/, 'admin'],
];

// query-string parameters of the current hash route (#/recruit?role=GK -> {role: 'GK'})
export function routeParams() {
  const q = (location.hash.split('?')[1] || '');
  return Object.fromEntries(new URLSearchParams(q));
}

const view = document.getElementById('view');
let renderToken = 0;

const TITLES = { '': 'Office', squad: 'Squad audit', recruit: 'Find targets', shortlist: 'Shortlist', plans: 'Transfer plans',
  plan: 'Transfer plan', scouting: 'Scouting reports', player: 'Player', compare: 'Compare', ai: 'AI fair value', bench: 'SQL vs NoSQL', admin: 'Admin' };
function renderNav() {
  const section = (location.hash || '#/').split(/[/?]/)[1] || '';
  const parent = { plan: 'plans', player: 'recruit', compare: 'recruit', ai: 'recruit' };
  const currentHref = '#/' + (parent[section] ?? section);
  for (const link of document.querySelectorAll('.primary-nav a')) {
    if (link.hash === currentHref || (currentHref === '#/' && link.getAttribute('href') === '#/')) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  document.getElementById('admin-link').hidden = !(auth.user && auth.user.role === 'admin');
  document.title = (TITLES[section] || 'Scoutbase') + ' · Scoutbase';
}

async function route() {
  const hash = location.hash || '#/';
  renderNav();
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
  const clubInput = h('input', { placeholder: 'Search your club…' });
  let clubId = null;
  let mode = 'login';
  const nameField = field('Display name', name);
  const clubField = field('Club you work for', clubInput);
  const clubNote = h('div', { class: 'note' }, 'New accounts join their club as a scout. Until an admin verifies the membership you work on your own targets only; the club’s shared shortlist and plans stay hidden (row-level security).');
  for (const el of [nameField, clubField, clubNote]) el.style.display = 'none';
  const toggle = h('a', { class: 'link', href: '#', onclick: (e) => {
    e.preventDefault(); mode = mode === 'login' ? 'register' : 'login';
    for (const el of [nameField, clubField, clubNote]) el.style.display = mode === 'register' ? '' : 'none';
    toggle.textContent = mode === 'login' ? 'Create an account instead' : 'I already have an account';
  } }, 'Create an account instead');
  modal('Sign in to Scoutbase', [
    message ? h('div', { class: 'note' }, message) : null,
    field('Username', user), nameField, field('Password', pass), clubField, clubNote,
    h('div', { class: 'note' }, h('b', {}, 'Demo accounts: '), h('code', {}, 'manager'), ' and ', h('code', {}, 'scout'),
      ' (Newcastle United), ', h('code', {}, 'rival'), ' (Aston Villa), ', h('code', {}, 'admin'), ' — password ',
      h('code', {}, 'Scoutbase2003!'), '. Passwords are checked by a pgcrypto bcrypt function inside PostgreSQL.'),
    toggle,
  ], [{ label: 'Continue', kind: 'primary', onClick: async () => {
    const body = { username: user.value.trim(), password: pass.value };
    if (mode === 'register') { body.display_name = name.value.trim() || body.username; body.club_id = clubId; }
    const session = await api.post(mode === 'login' ? '/api/auth/login' : '/api/auth/register', body);
    auth.set(session);
    toast(`Signed in as ${session.user.display_name} (${session.user.role}${session.user.club_name ? ', ' + session.user.club_name : ''})`);
  } }]);
  typeahead(clubInput, async (q) => (await api.get('/api/search', { q })).clubs.map(c => ({ label: c.name, sub: c.league_id || '', value: c.club_id })),
    (it) => { clubId = it.value; clubInput.value = it.label; });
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
    h('span', { class: 'pill brand', title: `Role enforced by the API and by row-level security${auth.user.club_name ? ` · ${auth.user.club_name}${auth.user.club_verified ? '' : ' (membership not verified yet)'}` : ''}` },
      `${auth.user.display_name.split(' ')[0]} · ${auth.user.club_name ? auth.user.club_name.replace(/ (FC|AFC)$/, '') : auth.user.role}`),
    h('button', { class: 'btn ghost sm', onclick: () => { auth.set(null); toast('Signed out'); } }, 'Sign out')));
}

// ---------------------------------------------------------------- global search
function mountSearch() {
  const input = h('input', { type: 'search', 'aria-keyshortcuts': 'Meta+K Control+K',
    'aria-label': 'Search players and clubs' });
  const phone = matchMedia('(max-width: 670px)');
  const setHint = () => { input.placeholder = 'Search'; };
  setHint();
  phone.addEventListener('change', setHint);
  const slot = document.getElementById('global-search');
  slot.appendChild(input);
  const wrap = typeahead(input, async (q) => {
    const r = await api.get('/api/search', { q });
    return [
      ...r.players.map(p => ({ label: p.name, sub: `${p.position || ''} · ${p.club || ''} · ${fmt.eur(p.market_value_eur)}`, href: `#/player/${p.player_id}` })),
      ...r.clubs.map(c => ({ label: c.name, sub: `Club – audit its squad${c.league_id ? ' · ' + c.league_id : ''}`, href: `#/squad?club=${c.club_id}` })),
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
  const tech = document.getElementById('tech-toggle');
  const showTech = () => tech.setAttribute('aria-checked', String(document.documentElement.dataset.tech === 'on'));
  showTech();
  tech.onclick = () => {
    const next = document.documentElement.dataset.tech === 'on' ? 'off' : 'on';
    document.documentElement.dataset.tech = next;
    try { localStorage.setItem('sb-tech', next); } catch (e) { /* ignore */ }
    showTech();
    toast(next === 'on' ? 'Database details on: every panel shows its engine and query' : 'Database details hidden');
  };
  const toggle = document.getElementById('theme-toggle');
  const showTheme = () => toggle.replaceChildren(icon('theme', 17));
  showTheme();
  toggle.onclick = () => {
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('sb-theme', next); } catch (e) { /* ignore */ }
    showTheme();
    route();
  };
  traceStore.listeners.add(() => {
    document.getElementById('trace-count').textContent = traceStore.count();
    if (document.getElementById('drawer').classList.contains('open')) renderDrawer();
  });
}

window.addEventListener('hashchange', route);
window.addEventListener('auth-changed', () => { renderUser(); route(); });
initChrome();
mountSearch();
renderUser();
route();
