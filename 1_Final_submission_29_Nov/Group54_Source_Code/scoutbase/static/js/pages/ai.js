// The AI fair-value model: what it does, how accurate it is (against two baselines), what
// drives value, and the market's most mispriced players.
import { api } from '../api.js';
import { h, clear, fmt, card, table, tile, rating, linkPlayer, seg, empty, spinner, avatar } from '../ui.js';
import { bars, lines, chartBox } from '../charts.js';
import { verdictChip, aiRange, addToShortlist } from '../recruit.js';

const FEATURE_LABEL = {
  age: 'Age', height_cm: 'Height', league_tier: 'League tier', big5_league: 'Big-five league', club_level: 'Club level',
  league_level: 'League level', contract_months: 'Contract left', years_at_club: 'Years at club', on_loan: 'On loan',
  apps_1: 'Appearances (last season)', starts_1: 'Starts (last season)', minutes_1: 'Minutes (last season)',
  goals_1: 'Goals (last season)', assists_1: 'Assists (last season)', clean_sheets_1: 'Clean sheets',
  apps_2: 'Appearances (2 seasons ago)', ga_2: 'Goals+assists (2 seasons ago)', apps_0: 'Appearances (this season)',
  ga_0: 'Goals+assists (this season)', continental_apps: 'European games', played_tier_1: 'Level played at',
  senior_caps: 'Senior caps', senior_goals: 'International goals', youth_caps: 'Youth caps', injuries_3y: 'Injuries (3 yrs)',
  days_missed_3y: 'Days injured (3 yrs)', currently_injured: 'Injured now', ga_per_app_1: 'Goals+assists per game',
  start_share_1: 'Share of games started', position: 'Position', foot: 'Foot',
};

export async function render(root) {
  const { card: m, predictions } = await api.get('/api/ai/model');
  const met = m.metrics, base = m.baselines;
  root.append(h('div', { class: 'page-head' },
    h('div', {}, h('small', { class: 'eyebrow' }, 'AI fair value'), h('h1', {}, 'What should a player cost?'),
      h('p', {}, 'A gradient-boosted tree model learns a player’s market value from his profile and output - age, position, minutes, goals and assists, caps, contract, injuries, and the level of his club and league - without ever seeing his own price. ',
        'Where the market price falls outside the model’s 80% range, the player is flagged as below or above the range: a signal to dig deeper, not a verdict.'))),
  h('div', { class: 'grid g4', style: { marginBottom: '16px' } },
    tile('Accuracy (R², log scale)', fmt.num(met.r2_log, 3), `ridge regression ${fmt.num(base.ridge_regression.r2_log, 3)} · naive ${fmt.num(base.position_age_median.r2_log, 3)}`, 'pg'),
    tile('Typical error', fmt.pct(met.median_ape, 0), `median absolute error; ${fmt.pct(met.within_50pct, 0)} within ±50%`, 'pg'),
    tile('80% range coverage', fmt.pct(met.interval_coverage_80, 1), `${fmt.pct(met.interval_coverage_80_raw, 1)} before conformal calibration`, 'pg'),
    tile('Players valued', fmt.num(predictions.scored), `${fmt.num(predictions.undervalued)} below range · ${fmt.num(predictions.overvalued)} above`, 'pg')));

  // ---------------------------------------------------------------- evaluation charts
  const cmp = chartBox(240), imp = chartBox(320), cal = chartBox(260), res = chartBox(240);
  root.append(
    h('div', { class: 'grid g2' },
      card('Better than the baselines?', { sub: `5-fold cross-validation on ${fmt.num(m.training.rows)} players: median error of each method (lower is better)`, engine: 'mongo' }, cmp.wrap),
      card('What drives a player’s value', { sub: 'permutation importance on held-out players: how much worse the model gets when a feature group is shuffled', engine: 'mongo' }, imp.wrap)),
    h('div', { class: 'grid g2', style: { marginTop: '16px' } },
      card('Calibration', { sub: 'players grouped by predicted value (deciles): median prediction vs median actual price', engine: 'mongo' }, cal.wrap),
      card('Prediction errors', { sub: 'log(actual / predicted) for every player, out-of-fold', engine: 'mongo' }, res.wrap)));
  setTimeout(() => {
    bars(cmp.canvas, ['Same position & age (median)', 'Ridge regression', 'Gradient boosting (this model)'],
      [{ label: 'Median error', data: [base.position_age_median.median_ape, base.ridge_regression.median_ape, met.median_ape].map(v => v * 100) }],
      { horizontal: true, yFormat: v => `${Math.round(v)}%` });
    bars(imp.canvas, m.group_importance.map(g => g.group), [{ label: 'Importance (MAE increase, log)', data: m.group_importance.map(g => g.importance) }],
      { horizontal: true, yFormat: v => fmt.num(v, 3) });
    lines(cal.canvas, m.calibration.map(c => `D${c.decile}`), [
      { label: 'Predicted', data: m.calibration.map(c => c.predicted_median_eur) },
      { label: 'Actual', data: m.calibration.map(c => c.actual_median_eur) }], { yFormat: fmt.eur, xTitle: 'Decile of predicted value (log scale)', logY: true });
    const edges = m.residuals.bin_edges_log;
    bars(res.canvas, m.residuals.counts.map((_, i) => `×${fmt.num(Math.exp((edges[i] + edges[i + 1]) / 2), 2)}`),
      [{ label: 'Players', data: m.residuals.counts }], { yFormat: v => fmt.num(v) });
  }, 0);

  // ---------------------------------------------------------------- mispriced players
  const listBox = h('div');
  const state = { kind: 'undervalued', position: '', max_age: '', max_value: '' };
  const pos = h('select', {}, h('option', { value: '' }, 'All positions'), ['Goalkeeper', 'Defender', 'Midfield', 'Attack'].map(p => h('option', { value: p }, p)));
  const age = h('input', { type: 'number', placeholder: 'Max age', min: 16, max: 45, style: { width: '90px' } });
  const val = h('input', { type: 'number', placeholder: 'Max €m', min: 1, style: { width: '90px' } });
  async function load() {
    clear(listBox).append(spinner());
    const rows = await api.get('/api/ai/mispriced', { kind: state.kind, position: pos.value || null, max_age: age.value || null,
      max_value: val.value ? Math.round(Number(val.value) * 1e6) : null, min_rating: 72, limit: 30 });
    clear(listBox).append(rows.length ? table([
      { label: 'Player', render: r => h('div', { class: 'row tight' }, avatar(r.name, r.image_url), h('div', {}, linkPlayer(r.player_id, r.name),
        h('small', { class: 'block muted' }, `${r.position} · ${r.age}`))) },
      { label: 'Club', render: r => h('div', {}, r.club_name || '–', h('small', { class: 'block muted' }, r.league_name || '')) },
      { label: 'Rating', align: 'c', render: r => rating(r.rating) },
      { label: 'Market', align: 'r', render: r => fmt.eur(r.market_value_eur) },
      { label: 'AI fair value', align: 'r', render: r => h('b', {}, fmt.eur(r.predicted_eur)) },
      { label: 'Price vs range', render: r => aiRange({ low: r.low_eur, predicted: r.predicted_eur, high: r.high_eur, market: r.market_value_eur }, { compact: true }) },
      { label: 'Fair / price', align: 'r', render: r => `×${fmt.num(r.fair_ratio, 2)}` },
      { label: 'Contract', render: r => fmt.date(r.contract_expires) },
      { label: '', render: r => state.kind === 'undervalued' ? h('button', { class: 'btn sm', onclick: () => addToShortlist(r) }, '+ Shortlist') : '' },
    ], rows) : empty('No players match.'));
  }
  [pos, age, val].forEach(el => { el.onchange = load; });
  root.append(card('The market’s most mispriced players', {
    sub: 'v_value_gap joined with v_player_card: price outside the calibrated 80% range, rating 72+', engine: 'pg',
    right: seg([['undervalued', 'Below range (bargains)'], ['overvalued', 'Above range (sell-high)']], 'undervalued', k => { state.kind = k; load(); }) },
  h('div', { class: 'row', style: { marginBottom: '10px' } }, pos, age, val), listBox));
  load();

  // ---------------------------------------------------------------- model card
  root.append(card('Model card', { sub: `document ${m._id} in MongoDB ml_models (the model registry); predictions are rows in PostgreSQL ai_valuations`, engine: 'both', style: { marginTop: '16px' } },
    h('div', { class: 'grid g2' },
      h('dl', { class: 'kv' },
        h('dt', {}, 'Task'), h('dd', {}, m.task), h('dt', {}, 'Target'), h('dd', {}, h('code', {}, m.target)),
        h('dt', {}, 'Algorithm'), h('dd', {}, `${m.algorithm.type} (${m.algorithm.library}); quantiles ${m.algorithm.quantiles.join(' / ')}`),
        h('dt', {}, 'Training data'), h('dd', {}, `${fmt.num(m.training.rows)} players valued in the 12 months to ${fmt.date(m.training.data_as_of)}; ${m.training.features.length} features engineered in SQL (v_player_features)`),
        h('dt', {}, 'Validation'), h('dd', {}, `${m.training.folds}-fold cross-validation; every stored prediction for a training player is out-of-fold`),
        h('dt', {}, 'Interval'), h('dd', {}, `10th-90th percentile models, widened by conformal calibration (×${fmt.num(Math.exp(met.conformal_margin_log), 2)}) so ${fmt.pct(met.interval_coverage_80, 0)} of unseen players fall inside`),
        h('dt', {}, 'Trained'), h('dd', {}, `${fmt.date(m.created_at)} in ${m.training.seconds}s`)),
      h('div', {},
        h('h3', {}, 'Accuracy by position'),
        table([{ label: 'Group', key: 'group' }, { label: 'Players', align: 'r', render: r => fmt.num(r.n) },
          { label: 'R²', align: 'r', render: r => fmt.num(r.r2_log, 3) }, { label: 'Median error', align: 'r', render: r => fmt.pct(r.median_ape, 0) }], m.by_position_group),
        h('h3', { style: { marginTop: '12px' } }, 'Accuracy by league level'),
        table([{ label: 'Level', key: 'tier' }, { label: 'Players', align: 'r', render: r => fmt.num(r.n) },
          { label: 'R²', align: 'r', render: r => fmt.num(r.r2_log, 3) }, { label: 'Median error', align: 'r', render: r => fmt.pct(r.median_ape, 0) }], m.by_league_level))),
    h('h3', { style: { marginTop: '14px' } }, 'Top individual features'),
    h('div', { class: 'chips' }, m.feature_importance.slice(0, 12).map(f => h('span', { class: 'pill' }, `${FEATURE_LABEL[f.feature] || f.feature} · ${fmt.num(f.importance, 3)}`))),
    h('div', { class: 'note', style: { marginTop: '14px' } }, h('b', {}, 'Limits. '),
      'The model sees statistics, not footage: it cannot see technique, personality or a superstar’s commercial pull, so the very best players tend to sit above its range. ',
      'Minutes are missing for most lower-league seasons (appearances are used instead), and league strength is approximated by the value of its squads. ',
      'Use a flag as a reason to scout a player, then let the scouting reports decide.')));
}
