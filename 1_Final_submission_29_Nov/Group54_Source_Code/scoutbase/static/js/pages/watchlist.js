import { api, auth } from '../api.js';
import { h, fmt, card, table, pageHead, linkPlayer, rating, toast, empty } from '../ui.js';
import { requireLogin } from '../app.js';

export async function render(root) {
  root.append(pageHead('Watchlist', 'Your private shortlist - a many-to-many between users and players. Row-level security means the query has no user filter at all: PostgreSQL only returns your rows.'));
  if (!auth.user) {
    root.append(h('div', { class: 'note' }, 'Sign in to see your watchlist.'));
    requireLogin('Sign in to see your private watchlist.');
    return;
  }
  const rows = await api.get('/api/watchlist');
  root.append(card(`${rows.length} players`, { engine: 'pg' }, rows.length ? table([
    { label: 'Priority', align: 'c', render: r => h('span', { class: 'pill' }, `P${r.priority}`) },
    { label: 'Player', render: r => linkPlayer(r.player_id, r.name) }, { label: 'Age', align: 'r', key: 'age' },
    { label: 'Position', key: 'position' }, { label: 'Club', key: 'club_name' },
    { label: 'Value now', align: 'r', render: r => fmt.eur(r.market_value_eur) },
    { label: 'When added', align: 'r', render: r => fmt.eur(r.value_when_added) },
    { label: 'Trend / month', align: 'r', render: r => r.eur_per_month === null || r.eur_per_month === undefined ? '–' :
      h('span', { class: r.eur_per_month >= 0 ? 'delta-up' : 'delta-down' }, `${r.eur_per_month >= 0 ? '+' : ''}${fmt.eur(r.eur_per_month)}`) },
    { label: 'Contract', render: r => fmt.date(r.contract_expires) }, { label: 'Rating', align: 'c', render: r => rating(r.rating) },
    { label: 'Note', render: r => h('span', { class: 'muted' }, r.note || '') },
    { label: '', render: r => h('button', { class: 'btn sm ghost', onclick: async (e) => {
      e.stopPropagation(); await api.del(`/api/watchlist/${r.player_id}`); toast('Removed'); e.target.closest('tr').remove();
    } }, 'Remove') },
  ], rows) : empty('Nothing here yet - use ☆ Watchlist on any player page.')));
}
