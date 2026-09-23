// API client: JSON over fetch, bearer token, and the "under the hood" query trace.

const TOKEN_KEY = 'sb-token';
const USER_KEY = 'sb-user';

function load(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
function save(key, v) { try { v === null ? localStorage.removeItem(key) : localStorage.setItem(key, v); } catch (e) { /* private mode */ } }

export const auth = {
  token: load(TOKEN_KEY),
  user: (() => { try { return JSON.parse(load(USER_KEY) || 'null'); } catch (e) { return null; } })(),
  set(session) {
    this.token = session ? session.token : null;
    this.user = session ? session.user : null;
    save(TOKEN_KEY, this.token);
    save(USER_KEY, this.user ? JSON.stringify(this.user) : null);
    window.dispatchEvent(new CustomEvent('auth-changed'));
  },
  is(role) {
    const rank = { scout: 1, manager: 2, admin: 3 };
    return !!this.user && (rank[this.user.role] || 0) >= (rank[role] || 0);
  },
};

// ---------------------------------------------------------------- query trace store
export const traceStore = {
  entries: [],        // [{request, method, status, at, queries:[...]}]
  listeners: new Set(),
  push(entry) {
    this.entries.unshift(entry);
    this.entries = this.entries.slice(0, 40);
    this.listeners.forEach(fn => fn());
  },
  reset() { this.entries = []; this.listeners.forEach(fn => fn()); },
  count() { return this.entries.reduce((n, e) => n + e.queries.length, 0); },
};

export class ApiError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body; }
}

function messageOf(body, status) {
  if (!body) return `Request failed (${status})`;
  if (typeof body.error === 'string') return body.error;
  if (typeof body.detail === 'string') return body.detail;
  if (Array.isArray(body.detail)) return body.detail.map(d => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ');
  return `Request failed (${status})`;
}

// One key per form: a double click or a resubmit after a lost response replays the first
// result on the server instead of creating a second squad / player / report.
export function newIdempotencyKey() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return `k-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

async function request(method, path, { params, body, idempotencyKey } = {}) {
  let url = path;
  if (params) {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== '') q.set(k, v);
    const qs = q.toString();
    if (qs) url += (url.includes('?') ? '&' : '?') + qs;
  }
  const headers = { 'Accept': 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (auth.token) headers['Authorization'] = `Bearer ${auth.token}`;
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
  const started = performance.now();
  const res = await fetch(url, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
  let json = null;
  try { json = await res.json(); } catch (e) { json = null; }
  const elapsed = performance.now() - started;
  traceStore.push({ request: `${method} ${url}`, status: res.status, at: new Date(), ms: elapsed,
                    queries: (json && json.trace) || [] });
  if (res.status === 401 && auth.token && !path.startsWith('/api/auth')) auth.set(null);
  if (!res.ok) throw new ApiError(messageOf(json, res.status), res.status, json);
  return json;
}

export const api = {
  get: (path, params) => request('GET', path, { params }).then(r => r.data),
  getFull: (path, params) => request('GET', path, { params }),
  post: (path, body = {}, opts = {}) => request('POST', path, { body, idempotencyKey: opts.idempotencyKey }).then(r => r.data),
  put: (path, body = {}) => request('PUT', path, { body }).then(r => r.data),
  patch: (path, body = {}) => request('PATCH', path, { body }).then(r => r.data),
  del: (path) => request('DELETE', path).then(r => r.data),
};
