// The Text LoRA dataset step's local file check: a failed check clears the
// previous preview, the same file can be chosen again, and the file field can
// be reached with the keyboard.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { TextLoRAWorkflow } from '../../src/components/TextLoRAWorkflow';
import { captureConsole, pageText, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';

async function mount() {
  const api = createMockApi();
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  captureConsole();
  const view = render(<AppProvider><TextLoRAWorkflow onBack={() => {}} /></AppProvider>);
  await settle(api);
  return { api, ...view };
}

const jsonl = (name, rows) => {
  const content = rows.map((r) => JSON.stringify(r)).join('\n');
  const file = new File([content], name, { type: 'application/jsonl' });
  // jsdom's Blob has no text(); the component reads the file with it.
  file.text = async () => content;
  return file;
};

const showCheck = async (container) => {
  await act(async () => { within(container).getByRole('button', { name: /Check a local .jsonl file/ }).click(); });
};

const choose = async (api, container, file) => {
  const input = container.querySelector('input[type="file"]');
  await act(async () => { fireEvent.change(input, { target: { files: [file] } }); });
  await settle(api);
};

const GOOD = jsonl('good.jsonl', [{ instruction: 'Say hi', input: '', output: 'hi' }]);
const BAD = jsonl('bad.jsonl', [{ instruction: 'Say hi', output: 'hi' }]);

describe('Text LoRA dataset check', () => {
  it('an invalid file clears the preview of the file checked before it', async () => {
    const { api, container } = await mount();
    await showCheck(container);
    await choose(api, container, GOOD);
    expect(container.querySelector('.preview-section')).not.toBeNull();
    expect(pageText(container)).toMatch(/Say hi/);

    await choose(api, container, BAD);
    expect(pageText(container)).toMatch(/Line 1: missing required fields \(input\)/);
    expect(container.querySelector('.preview-section')).toBeNull();
  });

  it('an invalid file clears the preview of a file picked under Browse', async () => {
    const { api, container } = await mount();
    await act(async () => { within(container).getByRole('button', { name: 'train.jsonl' }).click(); });
    await settle(api);
    expect(pageText(container)).toMatch(/FILE PREVIEW/);

    await showCheck(container);
    await choose(api, container, BAD);
    expect(pageText(container)).toMatch(/Line 1: missing required fields/);
    expect(container.querySelector('.preview-section')).toBeNull();
  });

  it('an empty file clears the previous preview too', async () => {
    const { api, container } = await mount();
    await showCheck(container);
    await choose(api, container, GOOD);
    await choose(api, container, jsonl('empty.jsonl', []));
    expect(pageText(container)).toMatch(/empty.jsonl has no rows/);
    expect(container.querySelector('.preview-section')).toBeNull();
  });

  it('empties the file field after each choice so the same file can be chosen again', async () => {
    const { api, container } = await mount();
    await showCheck(container);
    const input = container.querySelector('input[type="file"]');
    // jsdom fires change whatever the value; a browser fires it only when the
    // value differs, so the field must be emptied after each choice.
    const set = [];
    Object.defineProperty(input, 'value', {
      configurable: true,
      get: () => 'C:\\fakepath\\bad.jsonl',
      set: (v) => { set.push(v); },
    });
    await choose(api, container, BAD);
    expect(set).toEqual(['']);

    await choose(api, container, GOOD);
    expect(set).toEqual(['', '']);
    expect(pageText(container)).toMatch(/good.jsonl looks valid/);
    expect(pageText(container)).not.toMatch(/missing required fields/);
  });
});

// The file field is hidden from sight, not from the keyboard, and its label
// shows the focus ring.
describe('Text LoRA dataset check styles', () => {
  const css = readFileSync(join(process.cwd(), 'src/components/TextLoRA1Dataset.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map((m) => ({ selectors: m[1].split(',').map((x) => x.trim()), body: m[2] }));
  const bodyOf = (selector) => rules
    .filter((r) => r.selectors.includes(selector))
    .map((r) => r.body)
    .join('\n');

  it('hides the file field visually but keeps it focusable', () => {
    const field = bodyOf('.upload-input input');
    expect(field).not.toMatch(/display\s*:\s*none/);
    expect(field).not.toMatch(/visibility\s*:\s*hidden/);
    expect(field).toMatch(/position\s*:\s*absolute/);
    expect(field).toMatch(/width\s*:\s*1px/);
    expect(field).toMatch(/height\s*:\s*1px/);
    expect(field).toMatch(/clip-path\s*:\s*inset\(50%\)/);
    // The absolute field stays inside its label.
    expect(bodyOf('.upload-input')).toMatch(/position\s*:\s*relative/);
  });

  it('shows a focus ring on the label while the field has the focus', () => {
    expect(bodyOf('.upload-input:focus-within')).toMatch(/outline\s*:\s*2px solid/);
  });

  it('the file field is in the tab order', async () => {
    const { container } = await mount();
    await showCheck(container);
    const input = container.querySelector('.upload-input input[type="file"]');
    expect(input.tabIndex).toBe(0);
    expect(input.hasAttribute('hidden')).toBe(false);
  });
});
