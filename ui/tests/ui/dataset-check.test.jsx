// The Text LoRA dataset step's local file check: a failed check clears the
// previous preview, the same file can be chosen again, and the file field can
// be reached with the keyboard.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { TextLoRAWorkflow } from '../../src/components/TextLoRAWorkflow';
import { TextLoRA1Dataset } from '../../src/components/TextLoRA1Dataset';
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
  return new File([content], name, { type: 'application/jsonl' });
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

// A dataset can be many GB: only its start is read.
describe('Text LoRA dataset check: large and unreadable files', () => {
  const MIB = 1024 * 1024;
  const row = (instruction) => JSON.stringify({ instruction, input: '', output: 'hi' });
  const fileOf = (name, content) => new File([content], name);
  const alert = (container) => within(container).getByRole('alert').textContent;
  const rows = (container) => container.querySelectorAll('.preview-row').length;
  const check = async (file) => {
    const view = await mount();
    await showCheck(view.container);
    await choose(view.api, view.container, file);
    return view;
  };
  // A file whose read ends only when the test says so.
  const held = (name) => {
    const file = fileOf(name, row('late'));
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    file.slice = () => ({ text: () => promise });
    return { file, resolve, reject };
  };
  const gone = () => new DOMException('The file could not be found.', 'NotFoundError');

  it('reads only the first 1 MiB and leaves out the line that was cut off', async () => {
    const read = vi.spyOn(Blob.prototype, 'text');
    const { container } = await check(
      fileOf('big.jsonl', `${row('one')}\n${row('two')}\n${row('x'.repeat(2 * MIB))}\n`));
    expect(read.mock.contexts.map((blob) => blob.size)).toEqual([MIB + 2]);
    read.mockRestore();
    expect(alert(container)).toMatch(/big.jsonl looks valid in its first 2 rows/);
    expect(rows(container)).toBe(2);
  });

  it('takes three long rows', async () => {
    const long = row('x'.repeat(300 * 1024));
    const { container } = await check(fileOf('long.jsonl', `${long}\n${long}\n${long}\n${long}\n`));
    expect(alert(container)).toMatch(/looks valid in its first 3 rows/);
  });

  it('a multi-byte character cut at the end does no harm', async () => {
    const first = `${row('one')}\n`;
    const content = `${first}${'é'.repeat(MIB)}`;
    // The cut falls inside a two-byte character.
    expect((MIB - first.length) % 2).toBe(1);
    const { container } = await check(fileOf('accents.jsonl', content));
    expect(alert(container)).toMatch(/looks valid in its first row/);
  });

  // One row of exactly `size` bytes.
  const sized = (size) => row('x'.repeat(size - row('').length));

  it('takes a file of exactly 1 MiB', async () => {
    const file = fileOf('exact.jsonl', sized(MIB));
    expect(file.size).toBe(MIB);
    const { container } = await check(file);
    expect(alert(container)).toMatch(/looks valid in its first row/);
  });

  it.each([['LF', '\n'], ['CRLF', '\r\n']])('counts a line that ends at the limit as complete (%s)', async (_, end) => {
    const { container } = await check(fileOf('edge.jsonl', `${sized(MIB)}${end}${row('two')}${end}`));
    expect(alert(container)).toMatch(/looks valid in its first row/);
  });

  it('does not call a blank start a long line', async () => {
    const { container } = await check(fileOf('blank.jsonl', `${'\n'.repeat(MIB + 10)}${row('one')}\n`));
    expect(alert(container)).toBe('The first 1 MiB of blank.jsonl is blank, so it cannot be checked.');
  });

  it('takes the message away when a new choice starts, so it is announced again', async () => {
    const { api, container } = await check(BAD);
    expect(alert(container)).toMatch(/missing required fields/);
    const { file, resolve } = held('again.jsonl');
    await choose(api, container, file);
    expect(within(container).queryByRole('alert')).toBeNull();
    await act(async () => { resolve(row('late')); });
    expect(alert(container)).toMatch(/again.jsonl looks valid/);
  });

  it('says that a first line longer than the part read cannot be checked', async () => {
    const { container } = await check(fileOf('wide.jsonl', row('x'.repeat(2 * MIB))));
    expect(alert(container))
      .toBe('The first row of wide.jsonl does not end within the first 1 MiB, the most that is read here, so it cannot be checked.');
    expect(rows(container)).toBe(0);
  });

  it('takes a BOM and CRLF line ends', async () => {
    const { container } = await check(fileOf('windows.jsonl', `\uFEFF${row('one')}\r\n${row('two')}\r\n`));
    expect(alert(container)).toMatch(/looks valid in its first 2 rows/);
  });

  it('says why a file could not be read, and clears the previous preview', async () => {
    const { api, container } = await check(GOOD);
    const { file, reject } = held('gone.jsonl');
    await choose(api, container, file);
    await act(async () => { reject(gone()); });
    expect(alert(container)).toBe('Could not read gone.jsonl: The file could not be found.');
    expect(rows(container)).toBe(0);
  });

  it.each([
    ['content', (first) => first.resolve(row('late'))],
    ['failure', (first) => first.reject(gone())],
  ])('the late %s of an earlier choice does not replace the later one', async (_, finish) => {
    const first = held('slow.jsonl');
    const { api, container } = await check(first.file);
    await choose(api, container, GOOD);
    await act(async () => { finish(first); });
    expect(alert(container)).toMatch(/good.jsonl looks valid/);
    expect(pageText(container)).not.toMatch(/slow.jsonl|late/);
  });

  it('a read that ends after the step was left changes nothing', async () => {
    const api = createMockApi();
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    const onChange = vi.fn();
    const { container, unmount } = render(
      <TextLoRA1Dataset values={{}} onChange={onChange} onNext={() => {}} />);
    await settle(api);
    await showCheck(container);
    const { file, resolve } = held('slow.jsonl');
    await choose(api, container, file);
    unmount();
    await act(async () => { resolve(row('late')); });
    expect(onChange).not.toHaveBeenCalled();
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

  it('wraps a long file name in the message', () => {
    expect(bodyOf('.text-lora-dataset .error-message')).toMatch(/overflow-wrap\s*:\s*anywhere/);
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
