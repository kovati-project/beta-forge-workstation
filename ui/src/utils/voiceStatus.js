// How the Voice tab shows speech-to-text, from GET /api/voice/status.
//
// Whisper uses GPU memory, so it only runs in loadouts that include it (#250).
// A loadout without it answers whisper: "unavailable" plus whisper_reason: a
// normal state, shown as such and not as an error.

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
