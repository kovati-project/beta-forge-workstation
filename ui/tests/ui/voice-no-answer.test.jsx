// The Voice page tells "the loadout manager did not answer" apart from the API's
// own reasons for a failed transcription or Speak (ticket voice-error-reasons):
// a request that got no answer, or a gateway's 502/504 without the API's error
// body, is not shown as if Whisper or Piper had said something.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { createMockApi, reply } from '../../tools/mock-api/index.js';
import { voiceFailure } from '../../src/utils/voiceStatus';

class FakeMediaRecorder {
  constructor() { this.state = 'inactive'; this.mimeType = 'audio/webm'; }
  start() { this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    setTimeout(() => {
      this.ondataavailable?.({ data: new Blob(['spoken words'], { type: this.mimeType }) });
      this.onstop?.();
    }, 0);
  }
}

beforeEach(() => {
  globalThis.MediaRecorder = FakeMediaRecorder;
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: vi.fn(async () => ({ getTracks: () => [{ stop() {} }] })) },
    configurable: true,
  });
  globalThis.URL.createObjectURL = vi.fn(() => 'blob:voice');
  globalThis.URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  delete globalThis.MediaRecorder;
});

const offline = () => { throw new TypeError('Failed to fetch'); };
const gateway = (status) => () => ({ __reply: true, status, contentType: 'text/plain', text: 'Bad Gateway' });
const alertText = (container) => container.querySelector('.voice-error[role="alert"]')?.textContent ?? null;

async function click(api, el) {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
}

async function renderVoice(overrides) {
  const api = createMockApi({
    overrides: {
      'POST /api/voice/transcribe': () => ({ text: 'hello' }),
      ...overrides,
    },
  });
  const view = await renderPage('/voice', { api });
  const record = within(view.container).getByRole('button', { name: /Start|Recording/ });
  await click(api, record);
  await click(api, within(view.container).getByRole('button', { name: /Start|Recording/ }));
  return { ...view, api };
}

describe('Voice: a request that got no answer', () => {
  it.each([
    ['the connection failed', offline, 'Failed to fetch'],
    ["a gateway's own 502", gateway(502), 'HTTP 502'],
    ["a gateway's own 504", gateway(504), 'HTTP 504'],
  ])('transcription: %s', async (_name, answer, said) => {
    const { container } = await renderVoice({ 'POST /api/voice/transcribe': answer });
    expect(alertText(container)).toBe(`Transcription failed: the loadout manager did not answer (${said})`);
  });

  it.each([
    ['the connection failed', offline, 'Failed to fetch'],
    ["a gateway's own 502", gateway(502), 'HTTP 502'],
  ])('Speak: %s', async (_name, answer, said) => {
    const { api, container } = await renderVoice({ 'POST /api/voice/synthesize': answer });
    await click(api, within(container).getAllByRole('button', { name: /Speak/ })[0]);
    expect(alertText(container)).toBe(`Text-to-speech failed: the loadout manager did not answer (${said})`);
  });

  it("the API's own reasons are shown as they are", async () => {
    const { api, container } = await renderVoice({
      'POST /api/voice/synthesize': () => reply(504, { detail: { message: 'Piper did not answer within 60 s; it may be busy' } }),
    });
    await click(api, within(container).getAllByRole('button', { name: /Speak/ })[0]);
    expect(alertText(container)).toBe('Text-to-speech failed: Piper did not answer within 60 s; it may be busy');
    // and the helper says the same for each kind of error
    expect(voiceFailure('Speak failed', Object.assign(new Error('Piper unreachable'), { status: 502 })))
      .toBe('Speak failed: Piper unreachable');
    expect(voiceFailure('Speak failed', Object.assign(new TypeError('Failed to fetch'), { fetchFailed: true })))
      .toBe('Speak failed: the loadout manager did not answer (Failed to fetch)');
  });
});
