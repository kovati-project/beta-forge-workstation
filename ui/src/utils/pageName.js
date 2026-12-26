// Page title for the top bar, from the route. Nested routes (#/monitor/logs) keep
// their page's name; an address that App.jsx has no route for says so.
const PAGE_NAMES = {
  dashboard: 'Dashboard',
  loadout: 'Loadout',
  tools: 'Tools',
  training: 'Training',
  resources: 'Resources',
  expose: 'Expose',
  voice: 'Voice',
  monitor: 'Monitor',
  operations: 'Operations',
  admin: 'Admin',
  settings: 'Settings',
  setup: 'Setup',
  help: 'Help',
};

// The pages with one more path segment (/monitor/:tab? and so on).
const WITH_SUB_PATH = ['monitor', 'admin', 'help'];

export function pageNameFor(pathname) {
  const [first, ...rest] = String(pathname || '').split('/').filter(Boolean);
  if (first === undefined) return 'Dashboard'; // "/" redirects there
  const segment = first.toLowerCase(); // the router ignores case
  const known = Object.prototype.hasOwnProperty.call(PAGE_NAMES, segment)
    && rest.length <= (WITH_SUB_PATH.includes(segment) ? 1 : 0);
  return known ? PAGE_NAMES[segment] : 'Page not found';
}
