/**
 * Voice API Client
 * Wrapper for Whisper STT and Piper TTS endpoints
 */

import { apiError, formatDetail } from './apiErrors';

// An error of a step of recording, for micErrorText (voiceStatus.js): `stage` is
// 'insecure' (the page has no navigator.mediaDevices), 'microphone'
// (getUserMedia) or 'recorder' (MediaRecorder). The DOMException's name is kept.
function recordingError(stage, err) {
  const error = new Error(err?.message || String(err || 'unknown error'), { cause: err });
  error.name = err?.name || 'Error';
  error.stage = stage;
  return error;
}

export const voiceAPI = {
  async getStatus({ signal } = {}) {
    const res = await fetch('/api/voice/status', { signal });
    if (res.ok) return res.json();
    // 503 when a service is not ready, with the state of each one in `detail`:
    // the other may work.
    const detail = (await res.json().catch(() => null))?.detail;
    if (res.status === 503 && (detail?.whisper || detail?.piper)) {
      return { whisper: detail.whisper, piper: detail.piper, whisper_reason: detail.whisper_reason };
    }
    const message = formatDetail(detail);
    throw new Error(message ? `Status: ${res.status}: ${message}` : `Status: ${res.status}`);
  },

  async transcribeAudio(audioBlob, filename = voiceAPI.recordingFilename(audioBlob)) {
    const formData = new FormData();
    formData.append('file', audioBlob, filename);

    const res = await fetch('/api/voice/transcribe', {
      method: 'POST',
      body: formData,
    });

    if (!res.ok) throw await apiError(res, `HTTP ${res.status}`);
    return res.json();
  },

  async synthesizeSpeech(text, voice = 'en_US-lessac-high') {
    const res = await fetch('/api/voice/synthesize', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, voice }),
    });

    if (!res.ok) throw await apiError(res, `HTTP ${res.status}`);
    return res.blob();
  },

  async getVoices({ signal } = {}) {
    const res = await fetch('/api/voice/voices', { signal });
    if (!res.ok) throw await apiError(res, `HTTP ${res.status}`);
    return res.json();
  },

  async getModels() {
    const res = await fetch('/api/voice/models');
    if (!res.ok) throw new Error(`Models: ${res.status}`);
    return res.json();
  },

  /**
   * Start recording from the microphone.
   *
   * Returns { recorder, result, cancel }. `result` resolves to the recorded Blob
   * once recorder.stop() has run and the last chunk has arrived; the microphone
   * is released at that point. `cancel()` stops recording and releases the
   * microphone when the result is not wanted (leaving the page).
   *
   * Failures are recordingError()s, `result` rejects with one too.
   */
  async startRecording() {
    // Browsers offer the microphone only to a secure page (HTTPS or localhost).
    if (!navigator.mediaDevices?.getUserMedia) {
      throw recordingError('insecure', new Error('navigator.mediaDevices is not available on this page'));
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      throw recordingError('microphone', err);
    }
    const release = () => stream.getTracks().forEach((track) => track.stop());
    let mediaRecorder;
    try {
      if (typeof MediaRecorder === 'undefined') throw new Error('this browser cannot record audio');
      mediaRecorder = new MediaRecorder(stream);
    } catch (err) {
      release();
      throw recordingError('recorder', err);
    }
    const chunks = [];

    const result = new Promise((resolve, reject) => {
      mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) chunks.push(e.data);
      };
      mediaRecorder.onstop = () => {
        release();
        // The browser records in its own container (webm/opus in Chrome and
        // Firefox, mp4 in Safari), not WAV: label the blob with what it is.
        resolve(new Blob(chunks, { type: mediaRecorder.mimeType || 'audio/webm' }));
      };
      mediaRecorder.onerror = (e) => {
        release();
        reject(recordingError('recorder', e.error || new Error('recording failed')));
      };
    });
    result.catch(() => {}); // read at stop(); an error before that is not unhandled

    try {
      mediaRecorder.start();
    } catch (err) {
      release();
      throw recordingError('recorder', err);
    }
    const cancel = () => {
      if (mediaRecorder.state !== 'inactive') mediaRecorder.stop();
      release();
    };
    return { recorder: mediaRecorder, result, cancel };
  },

  /** A file name whose extension matches the recorded container, for Whisper. */
  recordingFilename(blob) {
    const type = (blob && blob.type) || '';
    if (type.includes('ogg')) return 'audio.ogg';
    if (type.includes('mp4') || type.includes('aac')) return 'audio.m4a';
    if (type.includes('wav')) return 'audio.wav';
    return 'audio.webm';
  },

  /**
   * Play an audio blob. Returns { audio, done, stop }: `done` resolves when
   * playback ends and rejects when it cannot play; the object URL is revoked
   * either way. `stop()` ends it early: it pauses and revokes the URL (done then
   * never settles).
   */
  playAudio(blob) {
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    const done = new Promise((resolve, reject) => {
      const finish = (fn, value) => {
        audio.onended = null;
        audio.onerror = null;
        URL.revokeObjectURL?.(url);
        fn(value);
      };
      audio.onended = () => finish(resolve);
      audio.onerror = () => finish(reject, new Error('the audio could not be played'));
      Promise.resolve(audio.play()).catch((err) => finish(reject, err));
    });
    const stop = () => {
      audio.onended = null;
      audio.onerror = null;
      audio.pause();
      URL.revokeObjectURL?.(url);
    };
    return { audio, done, stop };
  },
};
