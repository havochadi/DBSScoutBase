import { api } from '../api.js';
import { h, engine } from '../ui.js';
import { eventProfile } from './_event.js';

export async function render(root, sbId) {
  const d = await api.get(`/api/sbplayers/${sbId}`);
  const p = d.profile;
  if (p.tm_id) { location.hash = `#/player/${p.tm_id}`; return; }
  root.append(
    h('div', { class: 'page-head' }, h('div', {},
      h('h1', {}, p.name),
      h('p', {}, `${p.position} · ${p.teams.join(', ')} · `, engine('mongo', 'MongoDB only'),
        ' — this StatsBomb player has no Transfermarkt profile in our dataset, so only event data is available.'))),
    eventProfile(d, { onMatch: true }));
}
