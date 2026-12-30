import { noAnswer } from './apiErrors.js';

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

// What to say when recording could not start or failed, from a voiceAPI
// recording error (its `stage`, and the DOMException name of getUserMedia).
export function micErrorText(err) {
  const message = err?.message || 'unknown error';
  if (err?.stage === 'insecure') {
    return 'The browser offers the microphone only on a secure page: open the dashboard over HTTPS or on localhost.';
  }
  if (err?.stage === 'microphone') {
    switch (err.name) {
      case 'NotAllowedError':
      case 'SecurityError':
        return 'Microphone access was denied. Allow the microphone for this site in the browser and try again.';
      case 'NotFoundError':
      case 'OverconstrainedError':
        return 'No microphone was found. Connect one and try again.';
      case 'NotReadableError':
        return 'The microphone could not be opened: another application may be using it. Close that application and try again.';
      default:
        return `The microphone could not be opened: ${message}`;
    }
  }
  return `Recording failed: ${message}`;
}

// The line for a failed transcription or Speak. The API says how Whisper or Piper
// failed: did not answer in time (busy), closed the connection, or unreachable.
// No answer at all (noAnswer: the request failed, or a gateway's own 502/504)
// says nothing about them: it is the loadout manager that did not answer.
export const voiceFailure = (failed, err) => (noAnswer(err)
  ? `${failed}: the loadout manager did not answer (${err.message})`
  : `${failed}: ${err.message}`);
