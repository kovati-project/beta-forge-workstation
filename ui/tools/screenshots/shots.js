// What `npm run screenshots` photographs: every page, plus a few states.
// `route` is the hash route, `mode` the mock API mode (tools/mock-api), `overrides`
// replaces single endpoints, `click` (a CSS selector) is clicked before the shot,
// `steps` ([{ click } | { select, value }]) are done in order after that.
import { sse } from '../mock-api/index.js';

const incompleteSetup = {
  'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }),
};

// The wizard's later steps. The mock's image pull fails at step 5, so here the
// pull and the checks succeed.
const setupThatSucceeds = {
  ...incompleteSetup,
  'POST /api/setup/provision': () => sse(['Progress: 7/7', '\u2713 All images provisioned']),
  'POST /api/setup/validate': () => sse(['\u2713 Docker daemon', 'Progress: 3/3', '\u2713 Validation complete']),
};
const next = { click: '.setup-wizard-main .btn-primary' };
// What gets from each step to the one after it, from step 1 on.
const toNextStep = [
  [next],
  [next],
  [{ click: '.setup-wizard-main input[type="checkbox"]' }, next],
  [next, next],
  [next],
  [next],
];
const laterSetupSteps = toNextStep.map((_, i) => ({
  name: `setup-step${i + 2}`,
  route: '/setup',
  overrides: setupThatSucceeds,
  steps: toNextStep.slice(0, i + 1).flat(),
}));

export const SHOTS = [
  { name: 'dashboard', route: '/dashboard' },
  { name: 'loadout', route: '/loadout' },
  // the loadout assistant's saved configs (#249)
  { name: 'loadout-assistant-local', route: '/loadout', steps: [{ click: 'button:has-text("Configs")' }] },
  { name: 'loadout-assistant-anthropic', route: '/loadout', steps: [
    { select: 'select.la-picker', value: 'claude' }, { click: 'button:has-text("Configs")' }] },
  { name: 'loadout-assistant-bedrock', route: '/loadout', steps: [
    { select: 'select.la-picker', value: 'bedrock' }, { click: 'button:has-text("Configs")' }] },
  { name: 'loadout-assistant-new-bedrock', route: '/loadout', steps: [
    { click: 'button:has-text("Configs")' }, { select: 'select[aria-label="Edit config"]', value: '__new__' },
    { select: 'select[aria-label="Provider"]', value: 'bedrock' }] },
  { name: 'tools', route: '/tools' },
  { name: 'training', route: '/training' },
  { name: 'resources-models', route: '/resources?tab=models' },
  { name: 'resources-datasets', route: '/resources?tab=datasets' },
  { name: 'resources-checkpoints', route: '/resources?tab=checkpoints' },
  { name: 'resources-vectors', route: '/resources?tab=vectors' },
  { name: 'resources-storage', route: '/resources?tab=storage' },
  { name: 'expose', route: '/expose' },
  { name: 'voice', route: '/voice' },
  { name: 'monitor-overview', route: '/monitor' },
  { name: 'monitor-alerts', route: '/monitor/alerts' },
  { name: 'monitor-logs', route: '/monitor/logs' },
  { name: 'monitor-traces', route: '/monitor/traces' },
  { name: 'operations', route: '/operations' },
  { name: 'admin', route: '/admin' },
  { name: 'settings', route: '/settings' },
  { name: 'setup', route: '/setup', overrides: incompleteSetup },
  ...laterSetupSteps,
  { name: 'help', route: '/help' },
  { name: 'not-found', route: '/no-such-page' },
  // states
  { name: 'dashboard-unavailable', route: '/dashboard', mode: 'unavailable' },
  { name: 'dashboard-500', route: '/dashboard', mode: '500' },
  { name: 'monitor-overview-unavailable', route: '/monitor', mode: 'unavailable' },
  { name: 'monitor-overview-network', route: '/monitor', mode: 'network' },
  { name: 'monitor-overview-24h', route: '/monitor', click: '.rh-range-btn:last-child' },
  { name: 'monitor-alerts-401', route: '/monitor/alerts', mode: '401' },
  { name: 'settings-unavailable', route: '/settings', mode: 'unavailable' },
  { name: 'admin-unavailable', route: '/admin', mode: 'unavailable' },
  { name: 'operations-unavailable', route: '/operations', mode: 'unavailable' },
  { name: 'expose-500', route: '/expose', mode: '500' },
];

export const WIDTHS = [1440, 900];
