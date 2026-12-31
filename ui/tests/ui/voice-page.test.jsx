// The Voice page: Speak says the edited transcript, the service status is read
// again while the page is open, each recording failure says what went wrong, and
// the buttons of a running action keep the keyboard focus (BusyButton).
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { VOICE_STATUS_POLL_MS } from '../../src/components/VoiceChat';
import { micErrorText } from '../../src/utils/voiceStatus';

class FakeMediaRecorder {
  static instances = [];
  static failOnCreate = null;
  constructor(stream) {
    if (FakeMediaRecorder.failOnCreate) throw FakeMediaRecorder.failOnCreate;
    this.stream = stream;
    this.state = 'inactive';
    this.mimeType = 'audio/webm;codecs=opus';
    FakeMediaRecorder.instances.push(this);
  }
  start() { this.state = 'recording'; }
  stop() {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    setTimeout(() => {
      this.ondataavailable?.({ data: new Blob(['spoken words'], { type: this.mimeType }) });
      this.onstop?.();
    }, 0);
  }
}

const domError = (name, message = `${name} message`) => Object.assign(new Error(message), { name });

let tracks;
let getUserMedia;
let played;

const setMediaDevices = (value) => Object.defineProperty(navigator, 'mediaDevices', { value, configurable: true });

beforeEach(() => {
  FakeMediaRecorder.instances = [];
  FakeMediaRecorder.failOnCreate = null;
  tracks = [];
  getUserMedia = vi.fn(async () => {
    const track = { stop: vi.fn() };
    tracks.push(track);
    return { getTracks: () => [track] };
  });
  globalThis.MediaRecorder = FakeMediaRecorder;
  setMediaDevices({ getUserMedia });
  // Audio that plays until the test ends it.
  played = [];
  globalThis.URL.createObjectURL = vi.fn(() => 'blob:voice');
  globalThis.URL.revokeObjectURL = vi.fn();
  globalThis.Audio = class {
    constructor(src) { this.src = src; this.paused = true; played.push(this); }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    end() { this.onended?.(); }
  };
});

afterEach(() => {
  delete globalThis.MediaRecorder;
  vi.useRealTimers();
});

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

const recordButton = (container) => within(container).getByRole('button', { name: /Start|Recording/ });
const speakButtons = (container) => within(container).queryAllByRole('button', { name: /Speak|Playing/ });
const alertText = (container) => container.querySelector('.voice-error[role="alert"]')?.textContent ?? null;

async function renderVoice(overrides = {}) {
  const api = createMockApi({
    overrides: {
      'POST /api/voice/transcribe': () => ({ text: 'hello from the microphone' }),
      'POST /api/voice/synthesize': () => ({ __reply: true, status: 200, contentType: 'audio/wav', text: 'RIFF' }),
      ...overrides,
    },
  });
  const view = await renderPage('/voice', { api });
  return { ...view, api };
}

async function record(api, container) {
  await click(api, recordButton(container));
  await click(api, recordButton(container));
}

describe('Voice: Speak', () => {
  it('sends the text in the transcript box, with the user\'s edits', async () => {
    const { api, container } = await renderVoice();
    await record(api, container);
    const box = within(container).getByLabelText('Transcribed Text');
    expect(box.value).toBe('hello from the microphone');

    await act(async () => { fireEvent.change(box, { target: { value: 'hello, edited by hand' } }); });
    await click(api, speakButtons(container)[0]);

    const sent = api.callsTo('/api/voice/synthesize');
    expect(sent).toHaveLength(1);
    expect(sent[0].body.text).toBe('hello, edited by hand');
    expect(pageText(container)).toMatch(/hello, edited by hand/);
  });

  it('cannot speak an emptied transcript', async () => {
    const { api, container } = await renderVoice();
    await record(api, container);
    const box = within(container).getByLabelText('Transcribed Text');
    await act(async () => { fireEvent.change(box, { target: { value: '  ' } }); });
    expect(speakButtons(container)[0].disabled).toBe(true);
  });

  it('keeps the box and the entry when the box is emptied to retype', async () => {
    const { api, container } = await renderVoice();
    await record(api, container);
    const box = within(container).getByLabelText('Transcribed Text');
    await act(async () => { fireEvent.change(box, { target: { value: '' } }); });
    expect(within(container).getByLabelText('Transcribed Text')).toBe(box);
    expect(container.querySelector('.history-item p').textContent).toBe('hello from the microphone');
    expect(speakButtons(container)[0].disabled).toBe(true);

    await act(async () => { fireEvent.change(box, { target: { value: 'typed again' } }); });
    expect(speakButtons(container)[0].disabled).toBe(false);
    await click(api, speakButtons(container)[0]);
    expect(api.callsTo('/api/voice/synthesize')[0].body.text).toBe('typed again');
  });

  it('keeps the focus on Speak while it plays, and plays once for two clicks', async () => {
    const { api, container } = await renderVoice();
    await record(api, container);
    const speak = speakButtons(container)[0];
    speak.focus();
    await act(async () => { speak.click(); speak.click(); });
    await settle(api);
    expect(buttonState(speak)).toBe('busy');
    expect(speak.textContent).toMatch(/Playing/);
    expect(document.activeElement).toBe(speak);
    await click(api, speak);
    expect(api.callsTo('/api/voice/synthesize')).toHaveLength(1);

    await act(async () => { played[0].end(); });
    await settle(api);
    expect(buttonState(speak)).toBe('ready');
    await click(api, speak);
    expect(api.callsTo('/api/voice/synthesize')).toHaveLength(2);
  });

  it('can speak an entry again after another one cut it off', async () => {
    const { api, container } = await renderVoice();
    await record(api, container);
    await record(api, container);
    const [first, second] = speakButtons(container);
    await click(api, first);
    await click(api, second);
    expect(played[0].paused).toBe(true);
    expect(buttonState(first)).toBe('ready');
    await click(api, first);
    expect(api.callsTo('/api/voice/synthesize')).toHaveLength(3);
  });

  it('a Speak while another plays stops that one, and the other buttons stay usable', async () => {
    const { api, container } = await renderVoice();
    await record(api, container);
    await record(api, container);
    const [first, second] = speakButtons(container);
    await click(api, first);
    await click(api, second);
    // The first is ready and says so; a click on it stops the second and plays it.
    expect(buttonState(first)).toBe('ready');
    expect(first.getAttribute('aria-busy')).toBeNull();
    expect(buttonState(second)).toBe('busy');
    await click(api, first);
    expect(api.callsTo('/api/voice/synthesize')).toHaveLength(3);
    expect(played).toHaveLength(3);
    expect(played[1].paused).toBe(true);
    expect(played[2].paused).toBe(false);
    expect(buttonState(first)).toBe('busy');
    expect(buttonState(second)).toBe('ready');
    // Stopped audio is released.
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2);
  });

  it('drops the late answer of a Speak that another one replaced while it loaded', async () => {
    const answers = [];
    const { api, container } = await renderVoice({
      'POST /api/voice/synthesize': () => new Promise((resolve) => { answers.push(resolve); }),
    });
    await record(api, container);
    await record(api, container);
    const [first, second] = speakButtons(container);
    const audio = { __reply: true, status: 200, contentType: 'audio/wav', text: 'RIFF' };
    await act(async () => { fireEvent.click(first); });
    await act(async () => { fireEvent.click(second); });
    expect(buttonState(first)).toBe('ready');
    expect(buttonState(second)).toBe('busy');
    // The second answers first, then the first one's late answer arrives.
    await act(async () => { answers[1](audio); });
    await settle(api, { held: 1 });
    await act(async () => { answers[0](audio); });
    await settle(api);
    expect(played).toHaveLength(1);
    expect(played[0].paused).toBe(false);
    expect(buttonState(second)).toBe('busy');
    expect(buttonState(first)).toBe('ready');
    await act(async () => { fireEvent.click(first); });
    await settle(api, { held: 1 });
    expect(api.callsTo('/api/voice/synthesize')).toHaveLength(3);
    expect(played[0].paused).toBe(true);
  });

  it('stops and releases the audio when the page is left during playback', async () => {
    const { api, container, unmount } = await renderVoice();
    await record(api, container);
    await click(api, speakButtons(container)[0]);
    unmount();
    expect(played[0].paused).toBe(true);
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(1);
  });

  it('shows the API\'s message when synthesis fails', async () => {
    const { api, container } = await renderVoice({
      'POST /api/voice/synthesize': () => reply(502, { detail: { message: 'Piper returned HTTP 500' } }),
    });
    await record(api, container);
    await click(api, speakButtons(container)[0]);
    expect(alertText(container)).toBe('Text-to-speech failed: Piper returned HTTP 500');
  });
});

describe('Voice: which voice Speak uses', () => {
  const listed = (...names) => Object.fromEntries(names.map((n) => [n, { languages: [], description: n }]));
  const select = (container) => within(container).getByRole('combobox', { name: 'Voice' });
  const sentVoice = (api) => api.callsTo('/api/voice/synthesize').at(-1).body.voice;

  it('sends the first voice the API lists until the user picks one', async () => {
    const { api, container } = await renderVoice({
      'GET /api/voice/voices': () => listed('de_DE-thorsten-medium', 'en_US-ryan-high'),
    });
    await record(api, container);
    await click(api, speakButtons(container)[0]);
    expect(sentVoice(api)).toBe('de_DE-thorsten-medium');
    // The same button is busy until its audio ends.
    await act(async () => { played[0].end(); });
    await settle(api);

    await act(async () => { fireEvent.change(select(container), { target: { value: 'en_US-ryan-high' } }); });
    await click(api, speakButtons(container)[0]);
    expect(sentVoice(api)).toBe('en_US-ryan-high');
  });

  it('lists the voices again after Piper was away, and drops a pick that is gone', async () => {
    fakePollTimers();
    let piper = 'ready';
    let voices = listed('en_US-amy-medium', 'en_US-ryan-high');
    const { api, container } = await renderVoice({
      'GET /api/voice/status': () => ({ whisper: 'ready', piper }),
      'GET /api/voice/voices': () => voices,
    });
    await record(api, container);
    await act(async () => { fireEvent.change(select(container), { target: { value: 'en_US-ryan-high' } }); });

    const poll = async () => {
      await act(async () => { vi.advanceTimersByTime(VOICE_STATUS_POLL_MS); });
      await settle(api);
    };
    piper = 'error: unreachable';
    voices = listed('en_GB-alan-medium', 'en_US-amy-medium');
    await poll();
    piper = 'ready';
    await poll();

    expect(select(container).value).toBe('en_GB-alan-medium');
    await click(api, speakButtons(container)[0]);
    expect(sentVoice(api)).toBe('en_GB-alan-medium');
  });

  it.each([
    ['the list is empty', () => ({})],
    ['the list failed to load', () => reply(502, { detail: { message: 'Piper returned HTTP 500' } })],
  ])('names no voice while %s', async (_, answer) => {
    const { api, container } = await renderVoice({ 'GET /api/voice/voices': answer });
    await record(api, container);
    expect(select(container).selectedOptions[0].textContent).toBe('Default');
    await click(api, speakButtons(container)[0]);
    expect(api.callsTo('/api/voice/synthesize')[0].body).toEqual({ text: 'hello from the microphone' });
  });

  it('names no voice while the list is still loading', async () => {
    let answer;
    const { api, container } = await renderVoice({
      'GET /api/voice/voices': () => new Promise((resolve) => { answer = resolve; }),
    });
    const press = async (el) => {
      await act(async () => { fireEvent.click(el); });
      await settle(api, { held: 1 });
    };
    await press(recordButton(container));
    await press(recordButton(container));
    await press(speakButtons(container)[0]);
    expect(api.callsTo('/api/voice/synthesize')[0].body).toEqual({ text: 'hello from the microphone' });
    await act(async () => { answer({}); });
  });
});

describe('Voice: status', () => {
  it('reads the status again at once after a failed transcription (V3)', async () => {
    fakePollTimers();
    let whisper = 'ready';
    const { api, container } = await renderVoice({
      'GET /api/voice/status': () => (whisper === 'ready'
        ? { whisper, piper: 'ready' }
        : reply(503, { detail: { message: 'Voice services not ready', whisper, piper: 'ready' } })),
      'POST /api/voice/transcribe': () => {
        whisper = 'error: transcription failed (GPU or model fault)';
        return reply(502, { detail: { message: 'Whisper returned HTTP 500' } });
      },
    });
    expect(pageText(container)).toMatch(/STT: Ready/);
    await record(api, container);
    expect(alertText(container)).toBe('Transcription failed: Whisper returned HTTP 500');
    // no poll interval has passed: the page read the status because of the failure
    expect(api.callsTo('/api/voice/status')).toHaveLength(2);
    expect(pageText(container)).not.toMatch(/STT: Ready/);
    expect(pageText(container)).toMatch(/Speech-to-text is not ready \(transcription failed \(GPU or model fault\)\)/);
  });

  it('reads the status again on the poll, and stops when the page is left', async () => {
    fakePollTimers();
    let whisper = 'error: unreachable';
    const { api, container, unmount } = await renderVoice({
      'GET /api/voice/status': () => (whisper === 'ready'
        ? { whisper, piper: 'ready' }
        : reply(503, { detail: { message: 'Voice services not ready', whisper, piper: 'ready' } })),
    });
    expect(pageText(container)).toMatch(/STT: Offline/);
    expect(pageText(container)).toMatch(/Speech-to-text is not ready/);
    expect(recordButton(container).disabled).toBe(true);
    const reads = api.callsTo('/api/voice/status').length;
    expect(reads).toBe(1);

    whisper = 'ready';
    await act(async () => { vi.advanceTimersByTime(VOICE_STATUS_POLL_MS); });
    await settle(api);
    expect(api.callsTo('/api/voice/status')).toHaveLength(2);
    expect(pageText(container)).toMatch(/STT: Ready/);
    expect(pageText(container)).not.toMatch(/Speech-to-text is not ready/);
    expect(recordButton(container).disabled).toBe(false);
    // Piper was ready from the start: its voices are listed once.
    expect(api.callsTo('/api/voice/voices')).toHaveLength(1);

    unmount();
    await act(async () => { vi.advanceTimersByTime(VOICE_STATUS_POLL_MS * 5); });
    expect(api.callsTo('/api/voice/status')).toHaveLength(2);
  });

  it('keeps the last status and says so when a later read fails', async () => {
    fakePollTimers();
    let down = false;
    const { api, container } = await renderVoice({
      'GET /api/voice/status': () => (down ? reply(500, { detail: { message: 'boom' } }) : { whisper: 'ready', piper: 'ready' }),
    });
    down = true;
    await act(async () => { vi.advanceTimersByTime(VOICE_STATUS_POLL_MS); });
    await settle(api);
    expect(pageText(container)).toMatch(/STT: Ready/);
    expect(pageText(container)).toMatch(/The voice status could not be read again: Status: 500/);
  });

  it('a recording can be stopped when Whisper went away meanwhile', async () => {
    fakePollTimers();
    let whisper = 'ready';
    const { api, container } = await renderVoice({
      'GET /api/voice/status': () => (whisper === 'ready'
        ? { whisper, piper: 'ready' }
        : reply(503, { detail: { message: 'Voice services not ready', whisper, piper: 'ready' } })),
    });
    await click(api, recordButton(container));
    whisper = 'error: unreachable';
    await act(async () => { vi.advanceTimersByTime(VOICE_STATUS_POLL_MS); });
    await settle(api);
    expect(recordButton(container).textContent).toMatch(/Recording/);
    expect(recordButton(container).disabled).toBe(false);
  });
});

describe('Voice: recording errors', () => {
  it.each([
    ['NotAllowedError', /Microphone access was denied/],
    ['SecurityError', /Microphone access was denied/],
    ['NotFoundError', /No microphone was found/],
    ['OverconstrainedError', /No microphone was found/],
    ['NotReadableError', /another application may be using it/],
    ['AbortError', /The microphone could not be opened: AbortError message/],
  ])('getUserMedia %s', async (name, expected) => {
    getUserMedia.mockRejectedValueOnce(domError(name));
    const { api, container } = await renderVoice();
    await click(api, recordButton(container));
    expect(alertText(container)).toMatch(expected);
    expect(alertText(container)).not.toMatch(/Mic access denied/);
  });

  it('each kind has its own message', () => {
    const texts = ['NotAllowedError', 'NotFoundError', 'NotReadableError']
      .map((name) => micErrorText({ stage: 'microphone', name, message: 'x' }));
    expect(new Set(texts).size).toBe(3);
  });

  it('says HTTPS or localhost is needed when the page has no mediaDevices', async () => {
    setMediaDevices(undefined);
    const { api, container } = await renderVoice();
    await click(api, recordButton(container));
    expect(alertText(container)).toMatch(/secure page: open the dashboard over HTTPS or on localhost/);
  });

  it('a MediaRecorder that cannot start is a recording failure, and releases the microphone', async () => {
    FakeMediaRecorder.failOnCreate = domError('NotSupportedError', 'no supported format');
    const { api, container } = await renderVoice();
    await click(api, recordButton(container));
    expect(alertText(container)).toBe('Recording failed: no supported format');
    expect(tracks[0].stop).toHaveBeenCalled();
  });

  it('a recorder error during recording is a recording failure', async () => {
    const { api, container } = await renderVoice();
    await click(api, recordButton(container));
    const recorder = FakeMediaRecorder.instances[0];
    recorder.stop = function stop() {
      this.state = 'inactive';
      setTimeout(() => this.onerror?.({ error: domError('UnknownError', 'the device went away') }), 0);
    };
    await click(api, recordButton(container));
    expect(alertText(container)).toBe('Recording failed: the device went away');
    expect(api.callsTo('/api/voice/transcribe')).toHaveLength(0);
  });

  it('a failed upload shows the API\'s detail.message', async () => {
    const { api, container } = await renderVoice({
      'POST /api/voice/transcribe': () => reply(409, { detail: { message: "Whisper unavailable: not in the active loadout" } }),
    });
    await record(api, container);
    expect(alertText(container)).toBe('Transcription failed: Whisper unavailable: not in the active loadout');
  });
});

describe('Voice: record button', () => {
  it('keeps the focus while the recording is transcribed, and ignores clicks then', async () => {
    let answer;
    const { api, container } = await renderVoice({
      'POST /api/voice/transcribe': () => new Promise((resolve) => { answer = resolve; }),
    });
    const button = recordButton(container);
    button.focus();
    await click(api, button);
    await act(async () => { fireEvent.click(button); });
    await settle(api, { held: 1 });
    expect(buttonState(button)).toBe('busy');
    expect(document.activeElement).toBe(button);
    await act(async () => { fireEvent.click(button); });
    expect(getUserMedia).toHaveBeenCalledTimes(1);

    await act(async () => { answer({ text: 'done' }); });
    await settle(api);
    expect(buttonState(button)).toBe('ready');
    expect(document.activeElement).toBe(button);
  });
});
