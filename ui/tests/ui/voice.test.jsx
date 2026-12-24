// #266: the Voice page sent Whisper an empty clip. stopRecording stopped the
// recorder that captured the speech, then opened the microphone again and sent
// what a second recorder (started and stopped at once) had captured: nothing.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';

// A MediaRecorder that "records" one chunk of known bytes, delivered on stop().
class FakeMediaRecorder {
  static instances = [];
  constructor(stream) {
    this.stream = stream;
    this.state = 'inactive';
    this.mimeType = 'audio/webm;codecs=opus';
    FakeMediaRecorder.instances.push(this);
  }
  start() { this.state = 'recording'; }
  stop() {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    // Real browsers fire dataavailable, then stop, asynchronously.
    setTimeout(() => {
      this.ondataavailable?.({ data: new Blob(['spoken words'], { type: this.mimeType }) });
      this.onstop?.();
    }, 0);
  }
}

let tracks;
let getUserMedia;

beforeEach(() => {
  FakeMediaRecorder.instances = [];
  tracks = [];
  getUserMedia = vi.fn(async () => {
    const track = { stop: vi.fn() };
    tracks.push(track);
    return { getTracks: () => [track] };
  });
  globalThis.MediaRecorder = FakeMediaRecorder;
  Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true });
});

afterEach(() => {
  delete globalThis.MediaRecorder;
});

// Wrap the mock API's fetch to keep the multipart upload, which the mock does
// not record (it only parses string bodies).
function withUploads(api) {
  const uploads = [];
  const inner = api.fetch;
  api.fetch = async (url, init = {}) => {
    if (init.body instanceof FormData) uploads.push(init.body.get('file'));
    return inner(url, init);
  };
  return uploads;
}

async function renderVoice() {
  const api = createMockApi({
    overrides: { 'POST /api/voice/transcribe': () => ({ text: 'hello from the microphone' }) },
  });
  const uploads = withUploads(api);
  const view = await renderPage('/voice', { api });
  return { ...view, api, uploads };
}

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe('Voice: speech to text (#266)', () => {
  it('sends the recorded audio to Whisper and shows the transcript', async () => {
    const { container, api, uploads } = await renderVoice();
    const recordButton = () => within(container).getByRole('button', { name: /Start|Recording/ });

    await click(api, recordButton());
    expect(recordButton().textContent).toMatch(/Recording/);
    await click(api, recordButton());

    // One microphone stream, one recorder: no second capture after stop.
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(FakeMediaRecorder.instances).toHaveLength(1);
    // The microphone is released once the recording is done.
    expect(tracks[0].stop).toHaveBeenCalled();

    expect(uploads).toHaveLength(1);
    const file = uploads[0];
    expect(file.size).toBeGreaterThan(0);
    expect(file.size).toBe(new Blob(['spoken words']).size);
    expect(file.type).toMatch(/^audio\/webm/);
    expect(file.name).toBe('audio.webm');

    expect(pageText(container)).toMatch(/hello from the microphone/);
    expect(pageText(container)).not.toMatch(/Transcription failed/);
  });

  it('releases the microphone when the page is left while recording', async () => {
    const { container, api, unmount } = await renderVoice();
    await click(api, within(container).getByRole('button', { name: /Start/ }));
    expect(FakeMediaRecorder.instances[0].state).toBe('recording');

    unmount();
    expect(FakeMediaRecorder.instances[0].state).toBe('inactive');
    expect(tracks[0].stop).toHaveBeenCalled();
  });
});
