import { api, auth, newIdempotencyKey } from '../api.js';
import { h, clear, fmt, card, table, tabs, field, toast, typeahead, spinner, empty, linkPlayer, pageHead } from '../ui.js';
import { requireLogin } from '../app.js';

const POSITIONS = ['Goalkeeper', 'Centre-Back', 'Left-Back', 'Right-Back', 'Defensive Midfield', 'Central Midfield', 'Attacking Midfield',
  'Left Midfield', 'Right Midfield', 'Left Winger', 'Right Winger', 'Second Striker', 'Centre-Forward'];

export async function render(root) {
  root.append(pageHead('Admin', 'CRUD on reference data through stored functions and triggers, the tamper-proof audit trail, database introspection and live query plans. Admin-only - enforced by the API and again by row-level security in PostgreSQL.'));
  if (!auth.is('admin')) {
    root.append(h('div', { class: 'note' }, 'You need the ', h('b', {}, 'admin'), ' role. Sign in as ', h('code', {}, 'admin'), ' / ', h('code', {}, 'Scoutbase2003!'), '.'));
    requireLogin('The admin area requires the admin role.');
    return;
  }
  const body = h('div');
  const t = tabs([{ key: 'players', label: 'Players (CRUD)' }, { key: 'transfer', label: 'Record transfer' }, { key: 'audit', label: 'Audit log' },
    { key: 'activity', label: 'Activity feed' }, { key: 'stats', label: 'Database stats' }, { key: 'plans', label: 'Query plans' },
    { key: 'maint', label: 'Maintenance' }], 'players', (k) => show(k));
  root.append(t.el, body);
  async function show(k) { clear(body).append(spinner()); const el = await TABS[k](); clear(body).append(el); }
  await show('players');
}

// transfers and position changes are allowed even when a club's transfer plan includes the
// player; the plans this makes out of date are flagged there, and the admin is told how many
function flaggedNote(n) {
  return n ? ` · ${n} transfer plan${n > 1 ? 's are' : ' is'} now out of date and flagged` : '';
}

function playerPicker(label, onPick) {
  const input = h('input', { placeholder: 'Search player…' });
  const wrap = field(label, input);
  typeahead(input, async (q) => (await api.get('/api/search', { q })).players.map(p => ({ label: p.name, sub: `${p.club || ''} · ${fmt.eur(p.market_value_eur)}`, value: p })),
    (it) => { input.value = it.value.name; onPick(it.value); });
  return wrap;
}
function clubPicker(label, onPick) {
  const input = h('input', { placeholder: 'Search club…' });
  const wrap = field(label, input);
  typeahead(input, async (q) => (await api.get('/api/search', { q })).clubs.map(c => ({ label: c.name, sub: c.league_id || '', value: c })),
    (it) => { input.value = it.value.name; onPick(it.value); });
  return wrap;
}

const TABS = {
  async players() {
    const filters = await api.get('/api/players/filters');
    // ---- create
    const name = h('input', { placeholder: 'Full name' });
    const dob = h('input', { type: 'date', value: '2005-01-01' });
    const pos = h('select', {}, POSITIONS.map(p => h('option', {}, p)));
    const nat = h('select', {}, filters.nationalities.map(n => h('option', { value: n.country_id }, n.name)));
    const value = h('input', { type: 'number', value: 2, min: 0 });
    let club = null;
    let key = newIdempotencyKey();                // repeated clicks create the player once
    const created = h('div');
    const createCard = card('Create player', { sub: 'one transaction: INSERT player + citizenship + valuation', engine: 'pg' },
      h('div', { class: 'grid g2' }, field('Name', name), field('Date of birth', dob), field('Position', pos), field('Nationality', nat),
        field('Market value (€ millions)', value), clubPicker('Current club', (c) => { club = c; })),
      h('div', { class: 'row', style: { marginTop: '12px' } }, h('button', { class: 'btn primary', onclick: async () => {
        try {
          const r = await api.post('/api/admin/players', { name: name.value, date_of_birth: dob.value, position: pos.value,
            nationality_id: Number(nat.value), market_value_eur: Math.round(Number(value.value) * 1e6), current_club_id: club ? club.club_id : null },
            { idempotencyKey: key });
          key = newIdempotencyKey();
          toast(`Player ${r.player_id} created - the valuation trigger set their market value`);
          clear(created).append(h('div', { class: 'note' }, 'Created ', linkPlayer(r.player_id, `${name.value} (#${r.player_id})`), '. Ids for app-created players come from a sequence starting at 5,000,000.'));
        } catch (e) { toast(e.message, 'err', 'Rejected by the database'); }
      } }, 'Create'), created));

    // ---- edit / delete
    const editArea = h('div', {}, empty('Pick a player to update or delete.'));
    const editCard = card('Update or delete', { sub: 'UPDATE audited by trigger; DELETE cascades through foreign keys', engine: 'pg' },
      playerPicker('Player', async (p) => {
        const dep = await api.get(`/api/admin/players/${p.player_id}/dependents`);
        const height = h('input', { type: 'number', placeholder: 'e.g. 182', min: 140, max: 215 });
        const foot = h('select', {}, [['', '(unchanged)'], ['left', 'left'], ['right', 'right'], ['both', 'both']].map(([v, l]) => h('option', { value: v }, l)));
        const contract = h('input', { type: 'date' });
        clear(editArea).append(
          h('div', { class: 'grid g3', style: { marginTop: '12px' } }, field('Height (cm)', height), field('Foot', foot), field('Contract until', contract)),
          h('div', { class: 'row', style: { marginTop: '10px' } },
            h('button', { class: 'btn', onclick: async () => {
              const body = {};
              if (height.value) body.height_cm = Number(height.value);
              if (foot.value) body.foot = foot.value;
              if (contract.value) body.contract_expires = contract.value;
              try {
                const r = await api.patch(`/api/admin/players/${p.player_id}`, body);
                toast(`Updated ${r.updated.join(', ')} - see the audit log${flaggedNote(r.plans_flagged)}`, r.plans_flagged ? 'warn' : 'ok');
              }
              catch (e) { toast(e.message, 'err', 'Rejected by a CHECK constraint'); }
            } }, 'Save changes'),
            h('button', { class: 'btn danger', onclick: async () => {
              if (!confirm(`Delete ${p.name}? This cascades to ${Object.values(dep).reduce((a, b) => a + Number(b), 0)} dependent rows.`)) return;
              try { await api.del(`/api/admin/players/${p.player_id}`); toast(`${p.name} deleted (cascade)`); clear(editArea).append(empty('Deleted.')); }
              catch (e) { toast(e.message, 'err'); }
            } }, 'Delete player')),
          h('h3', { style: { margin: '14px 0 6px' } }, 'Rows a DELETE would cascade to'),
          table([{ label: 'Child table', key: 'k' }, { label: 'Rows', align: 'r', key: 'v' }], Object.entries(dep).map(([k, v]) => ({ k, v }))));
      }), editArea);

    const restrict = card('Referential integrity demo', { sub: 'ON DELETE RESTRICT protects history', engine: 'pg' },
      h('p', { class: 'muted', style: { marginTop: 0 } }, 'Transfers reference clubs with ON DELETE RESTRICT, so deleting a club with history must fail.'),
      h('button', { class: 'btn danger', onclick: async () => {
        try { await api.del('/api/admin/clubs/131'); toast('Deleted?!', 'warn'); }
        catch (e) { toast(e.message, 'err', 'Blocked by PostgreSQL'); }
      } }, 'Try to delete FC Barcelona'));
    return h('div', { class: 'grid g2' }, createCard, h('div', { class: 'grid' }, editCard, restrict));
  },

  async transfer() {
    let player = null, club = null;
    const date = h('input', { type: 'date', value: '2025-09-20' });
    const fee = h('input', { type: 'number', value: 0, min: 0 });
    const kind = h('select', {}, ['Transfer', 'Loan', 'Return from loan'].map(k => h('option', {}, k)));
    const newValue = h('input', { type: 'number', placeholder: 'optional' });
    const out = h('div');
    return h('div', { class: 'grid g2' },
      card('Record a transfer', { sub: 'record_transfer(): row lock → insert transfer → close/open club spells → update player → valuation, all-or-nothing', engine: 'pg' },
        h('div', { class: 'grid g2' }, playerPicker('Player', (p) => { player = p; }), clubPicker('To club', (c) => { club = c; }),
          field('Date', date), field('Type', kind), field('Fee (€ millions)', fee), field('New market value (€ millions)', newValue)),
        h('div', { class: 'row', style: { marginTop: '12px' } }, h('button', { class: 'btn primary', onclick: async () => {
          if (!player || !club) { toast('Pick a player and a club', 'warn'); return; }
          try {
            const r = await api.post('/api/admin/transfers', { player_id: player.player_id, to_club_id: club.club_id, transfer_date: date.value,
              fee_eur: Math.round(Number(fee.value || 0) * 1e6), kind: kind.value,
              new_value_eur: newValue.value ? Math.round(Number(newValue.value) * 1e6) : null });
            toast(`${r.player_name}: ${r.from_club} → ${r.to_club}${flaggedNote(r.plans_flagged)}`, r.plans_flagged ? 'warn' : 'ok');
            out.prepend(h('div', { class: 'note', style: { marginBottom: '8px' } }, `#${r.transfer_id} · ${r.player_name}: ${r.from_club} → ${r.to_club} (${fmt.eur(r.fee_eur)}) on ${fmt.date(r.transfer_date)}`));
          } catch (e) { toast(e.message, 'err', 'Transfer rejected'); }
        } }, 'Record transfer'))),
      h('div', { class: 'grid' },
        card('Rules enforced by the database', { engine: 'pg' }, h('ul', { style: { margin: 0, paddingLeft: '18px', color: 'var(--text-2)' } },
          h('li', {}, 'Only the admin role may call it (app_role() check + RLS on transfers).'),
          h('li', {}, 'Transfers must be chronological per player (SB013).'),
          h('li', {}, 'A player cannot move to the club he is already at (SB012), nor two clubs at once (GiST exclusion constraint on spells).'),
          h('li', {}, 'SELECT … FOR UPDATE locks the player row so concurrent transfers serialise.'),
          h('li', {}, 'The market-value trigger keeps players.market_value_eur / peak_value_eur in sync.')), out),
        valuationCard()));
  },

  async audit() {
    const rows = await api.get('/api/admin/audit', { limit: 100 });
    return card('Audit trail', { sub: 'written only by a SECURITY DEFINER trigger; the app role cannot INSERT/UPDATE/DELETE it', engine: 'pg' },
      table([{ label: 'When', render: r => fmt.date(r.changed_at) + ' ' + new Date(r.changed_at).toLocaleTimeString('en-GB') },
        { label: 'Table', key: 'table_name' }, { label: 'Op', render: r => h('span', { class: 'pill' }, r.operation) },
        { label: 'Key', render: r => h('code', {}, JSON.stringify(r.row_key)) }, { label: 'App user', key: 'app_user' }, { label: 'DB role', key: 'db_user' },
        { label: 'Change', render: r => h('code', { style: { fontSize: '11px' } }, r.operation === 'UPDATE' ? `${JSON.stringify(r.old_data)} → ${JSON.stringify(r.new_data)}` : JSON.stringify(r.new_data || r.old_data).slice(0, 160)) }],
      rows, { empty: 'No audited changes yet - edit a player or record a transfer.' }));
  },

  async activity() {
    const rows = await api.get('/api/admin/activity', { limit: 60 });
    return card('Activity feed', { sub: 'capped collection: fixed size, insertion order, oldest entries evicted automatically', engine: 'mongo' },
      table([{ label: 'When', render: r => fmt.ago(r.ts) }, { label: 'User', key: 'user' }, { label: 'Action', render: r => h('span', { class: 'pill' }, r.action) },
        { label: 'Details', render: r => h('code', {}, JSON.stringify(r.details || {})) }], rows));
  },

  async stats() {
    const s = await api.get('/api/admin/dbstats');
    return h('div', { class: 'grid g2' },
      card('PostgreSQL tables', { sub: `buffer cache hit ratio ${s.postgres.cache?.cache_hit_pct}% · ${fmt.num(s.postgres.cache?.commits)} commits`, engine: 'pg' },
        table([{ label: 'Table', render: r => `${r.schema}.${r.table_name}` }, { label: 'Rows ≈', align: 'r', render: r => fmt.num(r.approx_rows) },
          { label: 'Total', align: 'r', render: r => `${fmt.num(r.total_bytes / 1e6, 1)} MB` }, { label: 'Indexes', align: 'r', render: r => `${r.indexes} · ${fmt.num(r.index_bytes / 1e6, 1)} MB` }],
        s.postgres.tables)),
      h('div', { class: 'grid' },
        card('MongoDB collections', { engine: 'mongo' }, table([{ label: 'Collection', render: r => r.capped ? `${r.collection} (capped)` : r.collection },
          { label: 'Docs', align: 'r', render: r => fmt.num(r.count) }, { label: 'Data', align: 'r', render: r => `${fmt.num(r.size_bytes / 1e6, 1)} MB` },
          { label: 'On disk', align: 'r', render: r => `${fmt.num(r.storage_bytes / 1e6, 1)} MB` }, { label: 'Indexes', align: 'r', render: r => `${r.indexes} · ${fmt.num(r.index_bytes / 1e6, 1)} MB` }], s.mongodb)),
        card('Most used PostgreSQL indexes', { sub: 'pg_stat_user_indexes', engine: 'pg' }, table([{ label: 'Index', key: 'index_name' }, { label: 'Table', key: 'table_name' },
          { label: 'Scans', align: 'r', render: r => fmt.num(r.idx_scan) }, { label: 'Size', align: 'r', render: r => `${fmt.num(r.bytes / 1e6, 1)} MB` }], s.postgres.indexes.slice(0, 15)))));
  },

  async plans() {
    const out = h('div');
    const names = [['partition_pruning', 'Partition pruning', 'pg'], ['trigram_search', 'GIN trigram search', 'pg'], ['paid_transfers', 'Partial covering index', 'pg'],
      ['time_machine', 'GiST range index', 'pg'], ['rls_plans', 'Row-level security in the plan', 'pg'], ['target_finder', 'Target finder', 'pg'],
      ['mongo_zone', '2d geospatial index', 'mongo'], ['mongo_text', 'Text index', 'mongo'], ['mongo_player', 'Compound partial index', 'mongo']];
    const show = async (n) => {
      clear(out).append(spinner());
      const r = await api.get(`/api/admin/explain/${n}`);
      clear(out).append(r.engine === 'postgres'
        ? h('div', {}, h('pre', { class: 'code' }, r.sql), h('pre', { class: 'code', style: { maxHeight: '420px' } }, r.plan))
        : h('div', {}, h('pre', { class: 'code' }, JSON.stringify(r.stats, null, 2)), h('pre', { class: 'code', style: { maxHeight: '420px' } }, JSON.stringify(r.plan, null, 2))));
    };
    await show('partition_pruning');
    return card('Live query plans', { sub: 'EXPLAIN (ANALYZE, BUFFERS) and MongoDB explain()', engine: 'both' },
      h('div', { class: 'row', style: { marginBottom: '12px' } }, names.map(([n, l, e]) => h('button', { class: 'btn sm', onclick: () => show(n) }, h('span', { class: `dot ${e}` }), l))), out);
  },

  async maint() {
    const out = h('div');
    return card('Refresh analytics', { sub: 'CALL refresh_analytics() → REFRESH MATERIALIZED VIEW CONCURRENTLY (readers are never blocked)', engine: 'pg' },
      h('p', { class: 'muted', style: { marginTop: 0 } }, 'Ratings, club finances and value momentum are materialised views. After recording transfers or valuations, refresh them so rankings reflect the new data.'),
      h('button', { class: 'btn primary', onclick: async (e) => {
        e.target.disabled = true;
        const t0 = performance.now();
        try { const r = await api.post('/api/admin/refresh'); toast(`Refreshed ${r.refreshed.length} views`); out.prepend(h('div', { class: 'note' }, `Refreshed ${r.refreshed.join(', ')} in ${fmt.ms(performance.now() - t0)}`)); }
        catch (err) { toast(err.message, 'err'); }
        finally { e.target.disabled = false; }
      } }, 'Refresh materialised views'), h('div', { style: { marginTop: '12px' } }, out));
  },
};

function valuationCard() {
  let player = null;
  const date = h('input', { type: 'date', value: new Date().toISOString().slice(0, 10) });
  const value = h('input', { type: 'number', min: 0, step: 0.5, placeholder: 'e.g. 45' });
  const out = h('div', { class: 'muted', style: { fontSize: '12.5px', marginTop: '10px' } });
  return card('Add a market valuation', { sub: 'INSERT … ON CONFLICT DO UPDATE into the date-partitioned table; a trigger syncs the player row', engine: 'pg' },
    h('div', { class: 'grid g2' }, playerPicker('Player', (p) => { player = p; }), field('Date', date), field('Value (€ millions)', value)),
    h('div', { class: 'row', style: { marginTop: '12px' } }, h('button', { class: 'btn', onclick: async () => {
      if (!player || value.value === '') { toast('Pick a player and enter a value', 'warn'); return; }
      try {
        const r = await api.post('/api/admin/valuations', { player_id: player.player_id, valuation_date: date.value,
          value_eur: Math.round(Number(value.value) * 1e6) });
        clear(out).append(`Stored in partition ${r.partition}. ${player.name} is now valued at ${fmt.eur(r.market_value_eur)} `,
          `(as of ${fmt.date(r.market_value_date)}; peak ${fmt.eur(r.peak_value_eur)}) - the trigger only moves the current value when the new date is the latest.`);
        toast('Valuation saved');
      } catch (e) { toast(e.message, 'err', 'Valuation rejected'); }
    } }, 'Save valuation')), out);
}
