/**
 * Voice API Client
 * Wrapper for Whisper STT and Piper TTS endpoints
 */

export const voiceAPI = {
  async getStatus() {
    const res = await fetch('/api/voice/status');
    if (res.ok) return res.json();
    // 503 when a service is not ready, with the state of each one in `detail`:
    // the other may work.
    const detail = res.status === 503 ? (await res.json().catch(() => null))?.detail : null;
    if (detail?.whisper || detail?.piper) return { whisper: detail.whisper, piper: detail.piper, whisper_reason: detail.whisper_reason };
    throw new Error(`Status: ${res.status}`);
  },

  async transcribeAudio(audioBlob, filename = voiceAPI.recordingFilename(audioBlob)) {
    const formData = new FormData();
    formData.append('file', audioBlob, filename);

    const res = await fetch('/api/voice/transcribe', {
      method: 'POST',
      body: formData,
    });

    if (!res.ok) throw new Error(`Transcribe: ${res.status}`);
    return res.json();
  },

  async synthesizeSpeech(text, voice = 'en_US-lessac-high') {
    const res = await fetch('/api/voice/synthesize', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, voice }),
    });

    if (!res.ok) throw new Error(`Synthesize: ${res.status}`);
    return res.blob();
  },

  async getVoices() {
    const res = await fetch('/api/voice/voices');
    if (!res.ok) throw new Error(`Voices: ${res.status}`);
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
   */
  async startRecording() {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mediaRecorder = new MediaRecorder(stream);
    const chunks = [];
    const release = () => stream.getTracks().forEach((track) => track.stop());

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
        reject(e.error || new Error('recording failed'));
      };
    });

    mediaRecorder.start();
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
   * Play an audio blob. Returns { audio, done }: `done` resolves when playback
   * ends and rejects when it cannot play; the object URL is revoked either way.
   * Pause `audio` to stop early (done then never settles).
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
    return { audio, done };
  },
};
