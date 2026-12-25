// What a loadout switch (or stop) is doing, from /status `phase`
// (loadout-manager SWITCH_PHASES). Shared by the Dashboard's active-loadout
// banner and the Loadout page's switching banner so both say the same thing.
export const SWITCH_PHASE_TEXT = {
  pulling: 'downloading images (the running loadout keeps serving)',
  stopping: 'stopping services',
  checking_vram: 'checking free VRAM',
  starting: 'starting services',
  cleaning_up: 'start failed: stopping what was started',
  rolling_back: 'start failed: restarting the previous loadout',
};

// No phase yet (the switch was just requested and /status has not reported
// it) or one this UI does not know: describe the whole switch.
export const SWITCH_PHASE_FALLBACK = 'stopping services → draining VRAM → starting services';

export function switchPhaseText(phase) {
  return Object.prototype.hasOwnProperty.call(SWITCH_PHASE_TEXT, phase ?? '') ? SWITCH_PHASE_TEXT[phase] : SWITCH_PHASE_FALLBACK;
}
