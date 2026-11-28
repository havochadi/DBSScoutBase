import { api } from '../api.js';
import { h, fmt, card, table, rating, linkPlayer, linkClub, pageHead } from '../ui.js';
import { radar, chartBox } from '../charts.js';
import { FEATURE_LABEL } from './_event.js';
import { verdictChip, aiRange } from '../recruit.js';

const KEYS = ['np_xg', 'xa', 'key_passes', 'progressive_passes', 'progressive_carries', 'dribbles_won', 'pressures',
  'tackles_won', 'interceptions', 'aerials_won'];

export async function render(root, ids) {
  const rows = await api.get('/api/players/compare', { ids });
  const withEvents = rows.filter(r => r.events && r.events.pct);
  const radarCard = card('Playing style (percentiles per 90)', { sub: withEvents.length ? 'MongoDB profiles' : 'no event data for these players', engine: 'mongo' });
  if (withEvents.length) {
    const { wrap, canvas } = chartBox(360);
    radarCard.append(wrap);
    setTimeout(() => radar(canvas, KEYS.map(k => FEATURE_LABEL[k]), withEvents.slice(0, 4).map(r => ({
      label: r.name, data: KEYS.map(k => Math.round(((r.events.pct || {})[k] || 0) * 100)) }))), 0);
  }
  const metric = (label, fn) => ({ metric: label, ...Object.fromEntries(rows.map((r, i) => [`p${i}`, fn(r)])) });
  const facts = [
    metric('Club', r => linkClub(r.current_club_id, r.club_name)), metric('Position', r => r.position),
    metric('Age', r => r.age), metric('Nationality', r => r.nationality),
    metric('Market value', r => fmt.eur(r.market_value_eur)),
    metric('AI fair value', r => h('span', {}, fmt.eur(r.ai_value_eur), ' ', verdictChip(r.value_verdict))),
    metric('AI 80% range', r => aiRange({ low: r.ai_low_eur, predicted: r.ai_value_eur, high: r.ai_high_eur, market: r.market_value_eur }, { compact: true })),
    metric('Peak value', r => fmt.eur(r.peak_value_eur)),
    metric('Scoutbase rating', r => rating(r.rating)), metric('Form percentile', r => r.form_pct !== null && r.form_pct !== undefined ? fmt.pct(r.form_pct) : '–'),
    metric('Last 2 seasons: goals', r => r.recent_goals), metric('Last 2 seasons: assists', r => r.recent_assists),
    metric('G+A per appearance', r => r.ga_per_app), metric('Senior caps', r => r.caps),
    metric('Injuries (3 yrs)', r => r.injuries_3y ?? 0), metric('Days missed (3 yrs)', r => r.days_missed_3y ?? 0),
    metric('Contract until', r => fmt.date(r.contract_expires)),
  ];
  root.append(
    pageHead('Compare targets', 'Shortlisted players side by side: price and AI fair value, output, fitness and contract from PostgreSQL; playing style from MongoDB.'),
    h('div', { class: 'grid g2' },
      card('Head to head', { engine: 'pg' }, table([{ label: '', key: 'metric' },
        ...rows.map((r, i) => ({ label: r.name, render: x => x[`p${i}`], title: r.name }))], facts)),
      radarCard),
    h('div', { class: 'row', style: { marginTop: '12px' } }, rows.map(r => linkPlayer(r.player_id, `Open ${r.name} →`))));
}
