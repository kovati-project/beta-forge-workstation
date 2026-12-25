// How the Voice tab shows speech-to-text, from GET /api/voice/status.
//
// Whisper uses GPU memory, so it only runs in loadouts that include it (#250).
// A loadout without it answers whisper: "unavailable" plus whisper_reason: a
// normal state, shown as such and not as an error.

// The services that should answer and do not, as one text ('' when there are none).
export function voiceProblems(status) {
  return [['Speech-to-text', status?.whisper], ['Text-to-speech', status?.piper]]
    .filter(([, state]) => state !== 'ready' && state !== 'unavailable')
    .map(([name, state]) => `${name} is not ready (${String(state || 'no answer').replace(/^error: /, '')})`)
    .join('. ');
}

// { state: 'ready' | 'unavailable' | 'offline', label, reason }
export function sttState(status) {
  const whisper = status?.whisper;
  if (whisper === 'ready') return { state: 'ready', label: 'Ready', reason: '' };
  if (whisper === 'unavailable') {
    const reason = typeof status.whisper_reason === 'string' && status.whisper_reason
      ? status.whisper_reason
      : 'unavailable: not in the active loadout';
    return { state: 'unavailable', label: 'Not in this loadout', reason };
  }
  return { state: 'offline', label: 'Offline', reason: '' };
}
