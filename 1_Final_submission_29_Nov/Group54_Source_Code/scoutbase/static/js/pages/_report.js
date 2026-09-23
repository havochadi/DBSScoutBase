// Scouting report editor (MongoDB document) shared by the player and scouting pages.
import { api, newIdempotencyKey } from '../api.js';
import { h, modal, field, toast, typeahead } from '../ui.js';

const RATING_KEYS = ['technique', 'pace', 'physicality', 'vision', 'decision_making', 'work_rate'];

export async function openReportEditor({ player = null, report = null, onSaved = () => {} } = {}) {
  let chosen = player || (report ? { player_id: report.player.tm_id, name: report.player.name } : null);
  const draft = chosen && !report ? await api.get(`/api/reports/draft/${chosen.player_id}`).catch(() => null) : null;
  const src = report || {};
  const playerInput = h('input', { placeholder: 'Search a player…', value: chosen ? chosen.name : '', disabled: !!report });
  const overall = h('input', { type: 'range', min: 1, max: 10, value: src.overall || draft?.overall || 6 });
  const potential = h('input', { type: 'range', min: 1, max: 10, value: src.potential || Math.min(10, (draft?.overall || 6) + 1) });
  const ovLabel = h('b', {}, overall.value), potLabel = h('b', {}, potential.value);
  overall.oninput = () => { ovLabel.textContent = overall.value; };
  potential.oninput = () => { potLabel.textContent = potential.value; };
  const verdict = h('select', {}, ['Sign', 'Monitor', 'Pass'].map(v => h('option', { selected: (src.verdict || 'Monitor') === v }, v)));
  const summary = h('textarea', { rows: 4, placeholder: 'What did you see? (10-4000 characters)' },
    src.summary || (draft ? `Event-data context: ${draft.context}.` : ''));
  const strengths = h('input', { value: (src.strengths || draft?.strengths || []).join('; '), placeholder: 'Separate with ;' });
  const weaknesses = h('input', { value: (src.weaknesses || draft?.weaknesses || []).join('; '), placeholder: 'Separate with ;' });
  const tags = h('input', { value: (src.tags || draft?.tags || []).join(', '), placeholder: 'e.g. wonderkid, press-resistant' });
  const visibility = h('select', {}, [['team', 'Team (all scouts)'], ['private', 'Private (only me)']].map(([v, t]) =>
    h('option', { value: v, selected: (src.visibility || 'team') === v }, t)));
  const ratingInputs = RATING_KEYS.map(k => {
    const el = h('input', { type: 'number', min: 1, max: 10, value: src.ratings?.[k] ?? '', placeholder: '1-10', style: { width: '70px' } });
    return [k, el];
  });

  const body = [
    field('Player', playerInput),
    h('div', { class: 'grid g2' },
      field(h('span', {}, 'Overall ', ovLabel, '/10'), overall),
      field(h('span', {}, 'Potential ', potLabel, '/10'), potential)),
    h('div', { class: 'grid g2' }, field('Verdict', verdict), field('Visibility', visibility)),
    field('Summary', summary),
    field('Strengths', strengths), field('Weaknesses', weaknesses), field('Tags', tags),
    h('div', {}, h('div', { class: 'muted', style: { fontSize: '12px', marginBottom: '6px' } },
      'Attribute ratings (optional - stored as a flexible sub-document; any snake_case key is allowed)'),
      h('div', { class: 'row' }, ratingInputs.map(([k, el]) => field(k.replace('_', ' '), el)))),
    draft ? h('div', { class: 'note' }, 'Pre-filled from the player\'s StatsBomb percentiles (MongoDB profile). Edit freely.') : null,
  ];
  const key = newIdempotencyKey();                // saving twice creates the report once
  const close = modal(report ? 'Edit scouting report' : 'New scouting report', body, [
    { label: 'Cancel', onClick: () => {} },
    { label: report ? 'Save changes' : 'Save report', kind: 'primary', onClick: async () => {
      if (!chosen) throw new Error('Choose a player first');
      const split = (el, sep) => el.value.split(sep).map(x => x.trim()).filter(Boolean);
      const payload = {
        overall: Number(overall.value), potential: Number(potential.value), verdict: verdict.value,
        summary: summary.value.trim(), strengths: split(strengths, ';'), weaknesses: split(weaknesses, ';'),
        tags: split(tags, ','), visibility: visibility.value,
        ratings: Object.fromEntries(ratingInputs.filter(([, el]) => el.value).map(([k, el]) => [k, Number(el.value)])),
      };
      // editing sends the version it started from: if someone saved in between, the server answers 409
      if (report) await api.patch(`/api/reports/${report._id}`, { ...payload, version: report.version });
      else await api.post('/api/reports', { player_id: chosen.player_id, ...payload }, { idempotencyKey: key });
      toast(report ? 'Report updated (previous values archived in the same atomic update)' : 'Report saved to MongoDB');
      onSaved();
    } },
  ]);
  if (!report) {
    typeahead(playerInput, async (q) => (await api.get('/api/search', { q })).players.map(p => ({
      label: p.name, sub: `${p.position || ''} · ${p.club || ''}`, value: p })), (it) => {
      chosen = { player_id: it.value.player_id, name: it.value.name };
      playerInput.value = it.value.name;
    });
  }
  return close;
}
