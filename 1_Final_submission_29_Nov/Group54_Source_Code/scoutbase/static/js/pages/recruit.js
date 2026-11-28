// Target finder: who should we buy for this need? Ranked by six weighted, explainable
// components computed in PostgreSQL, optionally by playing style (MongoDB).
import { api, auth } from '../api.js';
import { h, clear, fmt, card, table, rating, linkPlayer, field, typeahead, debounce, spinner, empty, avatar } from '../ui.js';
import { icon } from '../icons.js';
import { routeParams } from '../app.js';
import { clubPrompt } from './squadaudit.js';
import { ROLES, ROLE_LABEL, verdictChip, aiRange, scoreBar, scoreLegend, contractText, statusPill, addToShortlist,
  COMPONENTS } from '../recruit.js';

const DEFAULT_WEIGHTS = { quality: 30, upgrade: 20, value: 20, youth: 10, availability: 10, contract: 10, style: 20 };
const PRESETS = {
  balanced: ['Balanced', DEFAULT_WEIGHTS],
  'win-now': ['Win now', { quality: 45, upgrade: 35, value: 5, youth: 0, availability: 15, contract: 0, style: 20 }],
  moneyball: ['Moneyball', { quality: 20, upgrade: 10, value: 45, youth: 10, availability: 5, contract: 10, style: 20 }],
  'build-for-future': ['Build for the future', { quality: 20, upgrade: 10, value: 15, youth: 40, availability: 10, contract: 5, style: 20 }],
};

export async function render(root) {
  const params = routeParams();
  const club = params.club ? Number(params.club) : (auth.user && auth.user.club_id);
  if (!club) {
    root.append(clubPrompt('Find targets', 'The target finder ranks players against a club’s needs. Choose a club, or sign in as its manager.'));
    return;
  }
  const needs = await api.get('/api/club/needs', { club });
  const state = {
    role: params.role || needs[0].role_code, max_fee: params.max_fee ? Number(params.max_fee) : null,
    min_age: null, max_age: null, max_tier: null, expiring: false, undervalued: false,
    weights: { ...DEFAULT_WEIGHTS }, like: null, likeName: null,
  };

  root.append(h('div', { class: 'page-head' },
    h('div', {}, h('small', { class: 'eyebrow' }, 'Recruit'), h('h1', {}, 'Find targets'),
      h('p', {}, 'Pick a position, set your limits, and see who fits best and why.')),
    h('div', { class: 'actions' }, h('a', { class: 'btn', href: '#/shortlist' }, icon('pipeline', 16), 'Shortlist'))));

  // role picker, ordered by need
  const roleBar = h('div', { class: 'role-picker', role: 'radiogroup', 'aria-label': 'Role to recruit for' });
  const drawRoles = () => clear(roleBar).append(...needs.map(n => h('button', {
    type: 'button', role: 'radio', 'aria-checked': String(n.role_code === state.role),
    class: `role-btn ${n.role_code === state.role ? 'active' : ''} ${n.need_score >= 30 ? 'hot' : n.need_score >= 15 ? 'warm' : ''}`,
    title: n.reasons.join('; ') || 'Well covered',
    onclick: () => { state.role = n.role_code; drawRoles(); load(); } },
  h('b', {}, n.role_code), h('small', {}, `need ${n.need_score}`))));
  drawRoles();

  // filters
  const num = (ph, w = '92px', attrs = {}) => h('input', { type: 'number', placeholder: ph, style: { width: w }, ...attrs });
  const fee = num('any', '100px', { min: 0, step: 1, value: state.max_fee ? state.max_fee / 1e6 : '' });
  const minAge = num('min', '70px', { min: 15, max: 45 }), maxAge = num('max', '70px', { min: 15, max: 45 });
  const tier = h('select', {}, h('option', { value: '' }, 'any level'), h('option', { value: 1 }, 'top flights only'),
    h('option', { value: 2 }, 'up to second tier'));
  const expiring = h('input', { type: 'checkbox' }), under = h('input', { type: 'checkbox' });
  const like = h('input', { placeholder: 'e.g. Pedri, Rodri…', style: { width: '200px' } });
  const likeChip = h('span');
  const presetBar = h('div', { class: 'seg preset-seg', role: 'group', 'aria-label': 'Priorities' });
  const filters = h('div', { class: 'filters' },
    field('Max fee (€m)', fee), field('Age', h('div', { class: 'row tight' }, minAge, '–', maxAge)), field('League level', tier),
    h('div', { class: 'field preset-field' }, h('span', {}, 'Priorities'), presetBar));
  const advanced = h('details', { class: 'advanced' },
    h('summary', {}, 'More filters and custom weights'),
    h('div', { class: 'filters' },
      h('label', { class: 'row tight' }, expiring, 'Contract ends ≤ 12 months'),
      h('label', { class: 'row tight' }, under, 'Priced below AI range only'),
      field('Plays like (event data)', h('div', { class: 'row tight' }, like, likeChip))));
  typeahead(like, async (q) => (await api.get('/api/search', { q })).players.map(p => ({ label: p.name, sub: p.club || '', value: p })),
    (it) => { state.like = it.value.player_id; state.likeName = it.value.name; like.value = ''; drawLike(); load(); });
  function drawLike() {
    clear(likeChip).append(state.like ? h('span', { class: 'filter-chip' }, state.likeName,
      h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Remove style reference',
        onclick: () => { state.like = null; drawLike(); drawWeights(); load(); } }, '✕')) : '');
    drawWeights();
  }
  const reload = debounce(() => {
    state.max_fee = fee.value ? Math.round(Number(fee.value) * 1e6) : null;
    state.min_age = minAge.value || null; state.max_age = maxAge.value || null; state.max_tier = tier.value || null;
    state.expiring = expiring.checked; state.undervalued = under.checked;
    load();
  }, 350);
  [fee, minAge, maxAge].forEach(el => { el.oninput = reload; });
  [tier, expiring, under].forEach(el => { el.onchange = reload; });

  // weights
  const weightsBox = h('div', { class: 'weights' });
  const presetMatches = (w) => Object.keys(DEFAULT_WEIGHTS).every(k => k === 'style' || w[k] === state.weights[k]);
  function drawWeights() {
    clear(presetBar).append(...Object.entries(PRESETS).map(([k, [label, w]]) => h('button', { type: 'button',
      class: presetMatches(w) ? 'active' : '', 'aria-pressed': String(presetMatches(w)),
      onclick: () => { state.weights = { ...w }; drawWeights(); load(); } }, label)));
    clear(weightsBox).append(
      h('div', { class: 'weight-grid' }, COMPONENTS.filter(([k]) => k !== 'style' || state.like).map(([k, label, title]) => {
        const out = h('output', {}, state.weights[k]);
        const slider = h('input', { type: 'range', min: 0, max: 50, step: 5, value: state.weights[k], 'aria-label': `${label} weight`,
          oninput: e => { state.weights[k] = Number(e.target.value); out.textContent = e.target.value; reload(); },
          onchange: () => drawPresetsOnly() });
        return h('label', { class: 'weight', title }, h('span', {}, h('i', { class: `swatch seg-${k}` }), label), slider, out);
      })));
  }
  function drawPresetsOnly() {
    for (const [i, [, [, w]]] of Object.entries(PRESETS).entries()) {
      const on = presetMatches(w);
      presetBar.children[i].classList.toggle('active', on);
      presetBar.children[i].setAttribute('aria-pressed', String(on));
    }
  }
  drawWeights();
  advanced.append(weightsBox);

  const results = h('div');
  root.append(card(null, { class: 'finder' }, roleBar, filters, advanced), h('div', { style: { height: '16px' } }), results);

  let version = 0;
  async function load() {
    const mine = ++version;
    const need = needs.find(n => n.role_code === state.role);
    clear(results).append(spinner());
    let data;
    try {
      data = await api.get('/api/recruit/targets', {
        club: params.club || null, role: state.role, max_fee: state.max_fee, min_age: state.min_age, max_age: state.max_age,
        max_tier: state.max_tier, expiring: state.expiring || null, undervalued: state.undervalued || null, like: state.like,
        ...Object.fromEntries(Object.entries(state.weights).map(([k, v]) => [`w_${k}`, v])), limit: 30,
      });
    } catch (e) {
      if (mine === version) clear(results).append(h('div', { class: 'note warn' }, e.message));
      return;
    }
    if (mine !== version) return;
    const rows = data.targets;
    const weights = { ...state.weights, style: state.like ? state.weights.style : 0 };
    clear(results).append(card(`${rows.length} ${ROLE_LABEL[state.role].toLowerCase()} candidates`, {
      sub: `recruitment_targets() in PostgreSQL${data.style ? ` + style similarity to ${data.style.reference.name} in MongoDB (${data.style.covered} with event data)` : ''}`,
      engine: data.style ? 'both' : 'pg', right: scoreLegend(weights) },
    need ? h('p', { class: 'finder-context' }, `Your best ${ROLE_LABEL[state.role].toLowerCase()}: `,
      h('b', {}, need.best_name || 'nobody'), need.best_rating ? ` (${need.best_rating})` : '',
      need.benchmark ? ` · a top-quarter side in your league has ${need.benchmark}` : '') : null,
    rows.length ? table([
      { label: '#', align: 'r', render: (r, i) => h('span', { class: 'muted' }, i + 1) },
      { label: 'Player', render: r => h('div', { class: 'row tight nowrap' }, avatar(r.name, r.image_url), h('div', {},
        linkPlayer(r.player_id, r.name),
        h('small', { class: 'block muted' }, `${r.age} · ${r.club || 'Without club'}${r.league ? ` · ${r.league}` : ''}`),
        r.report ? h('span', { class: `pill ${r.report.verdict === 'Sign' ? 'good' : ''}`, title: 'Latest scouting report' }, `${r.report.verdict} ${r.report.overall}/10`) : null)) },
      { label: 'Rating', align: 'c', render: r => rating(r.rating) },
      { label: 'Price vs AI value', render: r => h('div', { class: 'price-cell' },
        h('div', { class: 'row tight' }, h('b', {}, fmt.eur(r.market_value_eur)), verdictChip(r.value_verdict)),
        aiRange({ low: r.ai_low_eur, predicted: r.ai_value_eur, high: r.ai_high_eur, market: r.market_value_eur }, { compact: true })) },
      { label: 'Contract', render: r => contractText(r.contract_months) },
      { label: 'Fitness', title: 'Days missed through injury in the last 3 years', render: r => fitness(r) },
      { label: 'Score', render: r => scoreBar(r, weights) },
      { label: '', align: 'r', render: r => r.pipeline_status ? statusPill(r.pipeline_status) :
        h('button', { class: 'btn sm', onclick: () => addToShortlist({ ...r }, { role: state.role, onDone: () => load() }) }, '+ Shortlist') },
    ], rows, { limit: 10 }) : empty('Nobody matches these limits. Raise the fee or widen the age range.')));
  }
  load();
}

function fitness(r) {
  if (r.currently_injured) return h('span', { class: 'status bad' }, 'Injured');
  const d = r.days_missed_3y || 0;
  if (d < 30) return h('span', { class: 'status good' }, 'Fit');
  return h('span', { class: d >= 150 ? 'status warn' : 'muted' }, `${d} days out`);
}
