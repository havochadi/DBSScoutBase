import { s } from './ui.js';

// A shared 24-unit stroke grid keeps icons legible at navigation and button sizes.
const paths = {
  overview: 'M3 3h7v9H3z M14 3h7v5h-7z M3 16h7v5H3z M14 12h7v9h-7z',
  players: 'M16 21v-2a5 5 0 0 0-5-5H8a5 5 0 0 0-5 5v2 M14 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M17 4a4 4 0 0 1 0 7 M18 14a5 5 0 0 1 3 5v2',
  clubs: 'M12 2l8 3v6c0 5-4 8-8 11-4-3-8-6-8-11V5z M8 10l3 3 5-5',
  market: 'M3 7h17m-4-4 4 4-4 4 M21 17H4m4 4-4-4 4-4',
  squads: 'M9 3H3v16h18V3h-6 M9 2h6v4H9z M7 15l3-4 3 2 4-5',
  watchlist: 'M6 3h12v18l-6-4-6 4z',
  matches: 'M3 5h18v14H3z M12 5v14 M3 9h3v6H3 M21 9h-3v6h3 M14.5 12a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  zone: 'M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5 M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  leaders: 'M4 21v-7h4v7 M10 21V8h4v13 M16 21V3h4v18',
  network: 'M8 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M8 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M8 7l8 4 M8 17l8-4',
  reports: 'M14 3H5v18h14V8z M14 3v5h5 M8 12h7m-7 4h5',
  bench: 'M3 18a10 10 0 1 1 18 0z M12 15l5-6 M6 11l1 1 M11 7h1',
  admin: 'M4 6h5m4 0h7 M4 12h10m4 0h2 M4 18h2m4 0h10 M9 3v6m5 0v6m-8 0v6',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6',
  menu: 'M3 6h18 M3 12h18 M3 18h18',
  close: 'M6 6l12 12 M18 6 6 18',
  arrow: 'M4 12h15 M13 6l6 6-6 6',
  outward: 'M6 18 18 6 M6 6h12v12',
  activity: 'M2 12h5l3-8 4 16 3-8h5',
  theme: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 3v18',
  calendar: 'M4 5h16v16H4z M8 3v4m8-4v4 M4 10h16',
  trend: 'M3 17l6-6 4 3 8-9 M15 5h6v6',
  layers: 'M12 2l10 5-10 5L2 7z M2 12l10 5 10-5 M2 17l10 5 10-5',
  audit: 'M9 4h6v3H9z M7 5H5v16h14V5h-2 M8 12l2 2 4-4 M8 17h8',
  target: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0 M13 12a1 1 0 1 1-2 0 1 1 0 0 1 2 0',
  pipeline: 'M3 4h5v16H3z M10 4h5v11h-5z M17 4h4v7h-4z',
  ai: 'M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8z M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z',
  money: 'M3 6h18v12H3z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M6 9v6 M18 9v6',
  up: 'M12 19V5 M6 11l6-6 6 6',
  down: 'M12 5v14 M6 13l6 6 6-6',
};
export function icon(name, size = 18) {
  return s('svg', { class: 'icon', viewBox: '0 0 24 24', width: size, height: size,
    fill: 'none', stroke: 'currentColor', 'stroke-width': 1.7, 'stroke-linecap': 'round',
    'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false' }, s('path', { d: paths[name] }));
}
