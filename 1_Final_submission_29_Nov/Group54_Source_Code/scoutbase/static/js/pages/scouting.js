import { api, auth } from '../api.js';
import { h, clear, fmt, card, table, pageHead, field, debounce, modal, toast, linkPlayer, empty, seg, spinner } from '../ui.js';
import { openReportEditor } from './_report.js';
import { requireLogin } from '../app.js';

// a report outlives its player: deleted players keep their name but lose the link
const playerRef = (p) => p.deleted_at ? h('span', { title: 'player removed' }, `${p.name} (removed)`) : linkPlayer(p.tm_id, p.name);

export async function render(root) {
  const st = { q: '', verdict: '', tag: '', mine: false };
  const list = h('div', { class: 'grid' });
  const side = h('div', { class: 'grid' });
  const q = h('input', { type: 'search', placeholder: 'Full-text search, e.g. "progressive"', style: { width: '280px' },
    oninput: debounce(() => { st.q = q.value.trim(); load(); }, 300) });
  const verdict = seg([['', 'All'], ['Sign', 'Sign'], ['Monitor', 'Monitor'], ['Pass', 'Pass']], '', (v) => { st.verdict = v; load(); });
  const mine = h('input', { type: 'checkbox', onchange: () => { st.mine = mine.checked; load(); } });

  root.append(
    pageHead('Scouting reports', 'Your club’s reports on its targets - internal: a team report is read only by your club’s staff, a private one only by you. Reports are MongoDB documents: nested ratings, arrays of strengths and tags, an embedded revision history capped with $push/$slice, a weighted text index for search, and $jsonSchema validation at write time.',
      h('button', { class: 'btn primary', onclick: () => { if (requireLogin('Sign in to write scouting reports.')) openReportEditor({ onSaved: load }); } }, '+ New report')),
    h('div', { class: 'filters' }, field('Search', q), field('Verdict', verdict),
      auth.user ? h('label', { class: 'row tight', style: { height: '34px' } }, mine, 'Only mine') : null),
    h('div', { class: 'grid', style: { gridTemplateColumns: 'minmax(0, 2fr) minmax(280px, 1fr)' } }, list, side));

  async function load() {
    list.classList.add('skeleton');
    const [rows, stats] = await Promise.all([
      api.get('/api/reports', { q: st.q || null, verdict: st.verdict || null, tag: st.tag || null, mine: st.mine || null, limit: 60 }),
      api.get('/api/reports/stats')]);
    clear(list).classList.remove('skeleton');
    if (st.tag) list.append(h('div', { class: 'row' }, h('span', { class: 'pill brand' }, `tag: ${st.tag}`),
      h('button', { class: 'btn sm ghost', onclick: () => { st.tag = ''; load(); } }, 'clear')));
    if (!rows.length) list.append(empty('No reports match.'));
    for (const r of rows) {
      list.append(h('div', { class: 'card', style: { cursor: 'pointer' }, onclick: () => openDetail(r._id) },
        h('div', { class: 'row' }, h('b', { style: { fontSize: '15px' } }, r.player.name), h('span', { class: 'muted' }, r.player.position || ''),
          h('span', { class: 'spacer' }),
          r.score ? h('span', { class: 'pill', title: 'MongoDB textScore' }, `relevance ${fmt.num(r.score, 2)}`) : null,
          h('span', { class: `pill ${r.verdict === 'Sign' ? 'good' : r.verdict === 'Pass' ? 'bad' : ''}` }, `${r.verdict} · ${r.overall}/10`)),
        h('p', { style: { margin: '8px 0', color: 'var(--text-2)' } }, r.summary.length > 260 ? r.summary.slice(0, 260) + '…' : r.summary),
        h('div', { class: 'row tight' }, (r.tags || []).slice(0, 6).map(t => h('span', { class: 'pill', onclick: (e) => { e.stopPropagation(); st.tag = t; load(); } }, `#${t}`)),
          h('span', { class: 'spacer' }), h('small', {}, `${r.source === 'auto-draft' ? 'auto-draft · ' : ''}${r.author.username} · ${fmt.date(r.updated_at)}`))));
    }
    clear(side).append(
      card('Verdicts', { sub: '$facet branch 1: $group', engine: 'mongo' }, table([{ label: 'Verdict', render: x => x._id },
        { label: 'Reports', align: 'r', key: 'n' }, { label: 'Avg overall', align: 'r', render: x => fmt.num(x.avg_overall, 1) }], stats.by_verdict || [])),
      card('Top tags', { sub: '$facet branch 2: $unwind + $sortByCount', engine: 'mongo' },
        h('div', { class: 'chips' }, (stats.top_tags || []).map(t => h('span', { class: 'pill', style: { cursor: 'pointer' }, onclick: () => { st.tag = t._id; load(); } }, `#${t._id} · ${t.count}`)))),
      card('Highest rated', { sub: '$facet branch 3: $sort + $limit', engine: 'mongo' },
        table([{ label: 'Player', render: x => playerRef(x.player) }, { label: 'Overall', align: 'r', key: 'overall' },
          { label: 'Potential', align: 'r', key: 'potential' }], stats.top_rated || [])),
      card('Authors', { engine: 'mongo' }, table([{ label: 'Scout', render: x => x._id }, { label: 'Reports', align: 'r', key: 'n' }], stats.by_author || [])));
  }

  async function openDetail(id) {
    const r = await api.get(`/api/reports/${id}`);
    const canEdit = auth.user && (auth.user.user_id === r.author.user_id || auth.user.role === 'admin');
    const close = modal(`${r.player.name} · ${r.verdict}`, [
      h('div', { class: 'row' }, h('span', { class: 'pill brand' }, `Overall ${r.overall}/10`), r.potential ? h('span', { class: 'pill' }, `Potential ${r.potential}/10`) : null,
        h('span', { class: 'pill' }, r.visibility), h('span', { class: 'muted' }, `by ${r.author.username}, ${fmt.date(r.created_at)}`)),
      h('p', { style: { margin: 0 } }, r.summary),
      h('div', { class: 'grid g2' },
        h('div', {}, h('h3', {}, 'Strengths'), h('ul', {}, (r.strengths || []).map(x => h('li', {}, x)))),
        h('div', {}, h('h3', {}, 'Weaknesses'), h('ul', {}, (r.weaknesses || []).map(x => h('li', {}, x))))),
      r.ratings && Object.keys(r.ratings).length ? h('div', { class: 'chips' }, Object.entries(r.ratings).map(([k, v]) => h('span', { class: 'pill' }, `${k.replace('_', ' ')} ${v}/10`))) : null,
      (r.revisions || []).length ? h('div', {}, h('h3', {}, `Revision history (${r.revisions.length}, capped at 20 with $slice)`),
        table([{ label: 'When', render: x => fmt.date(x.at) }, { label: 'By', key: 'by' },
          { label: 'Previous values', render: x => h('code', {}, JSON.stringify(x.previous)) }], r.revisions.slice().reverse())) : null,
      h('details', {}, h('summary', { class: 'muted' }, 'Raw MongoDB document'), h('pre', { class: 'code' }, JSON.stringify(r, null, 2))),
      h('div', { class: 'row' }, r.player.deleted_at
        ? h('span', { class: 'muted' }, 'This player has since been removed from the database; the report is kept.')
        : linkPlayer(r.player.tm_id, 'Open player profile →')),
    ], canEdit ? [
      { label: 'Delete', kind: 'danger', onClick: async () => { await api.del(`/api/reports/${id}`); toast('Report deleted'); load(); } },
      { label: 'Edit', kind: 'primary', onClick: async () => { openReportEditor({ report: r, onSaved: load }); return true; } },
    ] : []);
  }

  list.append(spinner());
  await load();
}
