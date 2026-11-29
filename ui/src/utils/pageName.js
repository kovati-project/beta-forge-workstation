// Page title for the top bar, from the route. Matches the first path segment, so
// nested routes (#/monitor/logs) keep their page's name.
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

export function pageNameFor(pathname) {
  const segment = String(pathname || '').split('/')[1] || '';
  return Object.prototype.hasOwnProperty.call(PAGE_NAMES, segment) ? PAGE_NAMES[segment] : 'Dashboard';
}
