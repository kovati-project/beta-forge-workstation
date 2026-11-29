// What a loadout switch did to whisper-stt, as the short notice the UI shows.
//
// /status (and the /ws event) carry `whisper` after a switch that had to stop
// whisper for its VRAM: {action: 'stopped' | 'restarted' | 'left_stopped', gpu,
// held_gb, source: 'measured' | 'estimated', message}, or null when the switch
// left whisper alone. `message` is the backend's full explanation; it is kept as
// `detail` so the notice can show it under the headline.

const KNOWN_ACTIONS = new Set(['stopped', 'restarted', 'left_stopped']);

// { tone: 'warn' | 'info', text, detail } or null when there is nothing to say.
export function whisperNotice(whisper) {
  if (!whisper || typeof whisper !== 'object' || !KNOWN_ACTIONS.has(whisper.action)) return null;

  const gpu = Number.isInteger(whisper.gpu) ? ` on GPU ${whisper.gpu}` : '';
  const held = Number.isFinite(whisper.held_gb)
    ? ` (${whisper.source === 'measured' ? '' : '~'}${whisper.held_gb.toFixed(1)} GB ${
      whisper.source === 'measured' ? 'measured' : 'estimated'})`
    : '';
  const freed = `Whisper was stopped to free VRAM${gpu}${held}`;
  const detail = typeof whisper.message === 'string' ? whisper.message : '';

  switch (whisper.action) {
    case 'stopped':
      // Mid-switch: restart is decided once the new loadout is up.
      return { tone: 'info', text: `${freed} for this switch.`, detail };
    case 'restarted':
      return { tone: 'info', text: `${freed} during the switch and has been started again.`, detail };
    default:
      return {
        tone: 'warn',
        text: `${freed} and stays stopped. Start it from Services once a loadout that leaves room for it is active.`,
        detail,
      };
  }
}
