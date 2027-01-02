// The two training wizards as a user sees them: what is chosen stays chosen from
// step to step, both ways, and is what the summary and the settings to copy show;
// a number field can be emptied, and an unusable value blocks the step; and no
// step states something the page cannot know.
import { act, fireEvent, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fakePollTimers, pageText, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import { status } from '../../tools/mock-api/data.js';

const DIR = '/data/datasets/text/formatted';
const file = (name) => ({ name, size: 100, is_dir: false, modified: 1763632800 });
const LISTING = {
  'GET /api/storage/list': () => ({ files: [file('train.jsonl'), file('support chats: v2.jsonl')], path: DIR }),
  'GET /api/storage/preview': (r) => ({
    path: r.query.get('path'), lines: [`first line of ${r.query.get('path').split('/').pop()}`], total_lines: 1,
  }),
};

// The wizard, driven the way a user would.
async function open(mode, overrides = {}) {
  const view = await renderPage('/training', { overrides: { ...LISTING, ...overrides } });
  const { container, api } = view;
  const screen = within(container);
  const act_ = async (fn) => {
    await act(async () => { fn(); });
    await settle(api);
  };
  const button = (name) => screen.getByRole('button', { name });
  const click = (name) => act_(() => fireEvent.click(button(name)));
  const field = (label) => screen.getByLabelText(label);
  const type = (label, value) => act_(() => fireEvent.change(field(label), { target: { value } }));
  const next = () => click(mode === 'text' ? /^Next/ : /^Continue/);
  const back = () => click(/^← Back$/);
  const nextButton = () => button(mode === 'text' ? /^Next/ : /^Continue/);
  const text = () => pageText(container);
  const code = (title) => screen.getByRole('region', { name: title }).textContent;
  await click(mode === 'text' ? /Text Model/ : /Image Model/);
  return { ...view, screen, button, click, field, type, next, back, nextButton, text, code, act: act_ };
}

const AXOLOTL = 'Settings for configs/axolotl/qlora_4gpu.yml';
const KOHYA = 'Settings for configs/kohya/sdxl_lora.toml';
const ACK = 'I understand active inference will be interrupted';

// Steps 1 to 4 with nothing left at its default.
async function chooseEverything(w) {
  await w.click('train.jsonl');
  await w.next();
  await w.type('Base model', 'qwen2.5-7b-instruct');
  await w.next();
  await w.type('LoRA Rank', '32');
  await w.type('LoRA Alpha', '48');
  await w.type('Learning Rate', '5e-5');
  await w.type('Epochs', '7');
  await w.type('Micro Batch Size', '3');
  await w.type('Gradient Accumulation', '5');
  await w.next();
  await w.act(() => fireEvent.click(w.field(ACK)));
  await w.next();
}

const EXPECTED_YAML = [
  '# base model: Qwen/Qwen2.5-7B-Instruct (Hugging Face)',
  'base_model: /workspace/models/qwen2.5-7b-instruct',
  'datasets:',
  '  - path: /workspace/datasets/formatted/train.jsonl',
  '    type: alpaca',
  'lora_r: 32',
  'lora_alpha: 48',
  'learning_rate: 5e-5',
  'num_epochs: 7',
  'micro_batch_size: 3',
  'gradient_accumulation_steps: 5',
  '# inside fsdp_config, this line has to read:',
  '#   fsdp_transformer_layer_cls_to_wrap: Qwen2DecoderLayer',
].join('\n');

describe('Text LoRA wizard: what is chosen reaches the last step', () => {
  it('lists the folder the trainer reads', async () => {
    const w = await open('text');
    expect(w.api.callsTo('/api/storage/list').map((c) => new URLSearchParams(c.query).get('path'))).toEqual([DIR]);
    expect(w.button(`● Browse ${DIR}/`).getAttribute('aria-pressed')).toBe('true');
    expect(w.text()).not.toMatch(/\/data\/training/);
  });

  it('shows the dataset, model and every setting in the summary and the settings to copy', async () => {
    const w = await open('text');
    await chooseEverything(w);
    const summary = w.container.querySelector('.summary-box').textContent.replace(/\s+/g, ' ');
    expect(summary).toContain(`Dataset:${DIR}/train.jsonl`);
    expect(summary).toContain('Model:Qwen2.5-7B');
    expect(summary).toContain('r=32 α=48 · LR=5e-5 · 7 epochs');
    expect(summary).toContain('micro batch 3 · gradient accumulation 5');
    expect(summary).toContain('Loadout:training-lora-text');
    expect(w.code(AXOLOTL)).toBe(EXPECTED_YAML);
    expect(w.button('Start Training').disabled).toBe(true);
    expect(w.api.calls.filter((c) => c.method === 'POST')).toEqual([]);
    expect(w.con.all()).toEqual([]);
  });

  it('keeps every choice going back to the first step and forward again', async () => {
    const w = await open('text');
    await chooseEverything(w);

    await w.back();
    expect(w.field(ACK).checked).toBe(true);
    await w.back();
    expect(w.field('LoRA Rank').value).toBe('32');
    expect(w.field('LoRA Alpha').value).toBe('48');
    expect(w.field('Learning Rate').value).toBe('5e-5');
    expect(w.field('Epochs').value).toBe('7');
    expect(w.field('Micro Batch Size').value).toBe('3');
    expect(w.field('Gradient Accumulation').value).toBe('5');
    expect(w.text()).toContain('3 × 5 × 4 = 60');
    await w.back();
    expect(w.field('Base model').value).toBe('qwen2.5-7b-instruct');
    await w.back();
    expect(w.button('train.jsonl').getAttribute('aria-pressed')).toBe('true');
    expect(w.text()).toContain('first line of train.jsonl');
    expect(w.nextButton().disabled).toBe(false);

    for (let i = 0; i < 4; i += 1) await w.next();
    expect(w.code(AXOLOTL)).toBe(EXPECTED_YAML);
  });

  it('keeps a change made on a step that is left with Back, and uses it', async () => {
    const w = await open('text');
    await w.click('train.jsonl');
    await w.next();
    await w.next();
    await w.type('Epochs', '9');
    await w.type('LoRA Rank', '16');
    await w.back(); // not Next
    await w.type('Base model', 'llama-70b');
    await w.back();
    await w.click('support chats: v2.jsonl');
    await w.next();
    expect(w.field('Base model').value).toBe('llama-70b');
    await w.next();
    expect(w.field('Epochs').value).toBe('9');
    expect(w.field('LoRA Rank').value).toBe('16');
    await w.next();
    await w.act(() => fireEvent.click(w.field(ACK)));
    await w.next();
    const yaml = w.code(AXOLOTL);
    // quoted, or YAML reads a key
    expect(yaml).toContain('  - path: "/workspace/datasets/formatted/support chats: v2.jsonl"');
    expect(yaml).toContain('base_model: /workspace/models/llama-2-70b-hf');
    expect(yaml).toContain('num_epochs: 9');
    expect(yaml).toContain('lora_r: 16');
    // The shipped config wraps Qwen2's layer; another family needs its own.
    expect(yaml).toContain('#   fsdp_transformer_layer_cls_to_wrap: LlamaDecoderLayer');
  });

  it('shows the lines of the file chosen last, also when an older preview answers later', async () => {
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    const w = await open('text');
    const real = window.fetch;
    window.fetch = async (url, init) => {
      if (String(url).includes('train.jsonl')) await held;
      return real(url, init);
    };
    await act(async () => { fireEvent.click(w.button('train.jsonl')); });
    await w.click('support chats: v2.jsonl');
    await act(async () => { release(); });
    await settle(w.api);
    expect(w.text()).toContain('first line of support chats: v2.jsonl');
    expect(w.text()).not.toContain('first line of train.jsonl');
  });

  it('shows why the preview of the chosen file fails when coming back to it', async () => {
    let gone = false;
    const w = await open('text', {
      'GET /api/storage/preview': () => (gone ? reply(404, { detail: { message: 'File not found' } })
        : { lines: ['a line'] }),
    });
    await w.click('train.jsonl');
    await w.next();
    gone = true;
    await w.back();
    expect(w.text()).toContain('Failed to load preview: File not found');
  });
});

describe('Text LoRA wizard: the dataset in the settings to copy', () => {
  // Where compose.training.yml puts the host's datasets in the axolotl container.
  const compose = readFileSync(resolve(__dirname, '../../../docker/compose.training.yml'), 'utf-8');
  const [, mount] = compose.match(/- \/data\/datasets\/text:(\S+)\n\s+- \/data\/checkpoints\/axolotl:/);

  it.each(['train.jsonl', 'support chats: v2.jsonl'])('names %s by its full path in the container', async (name) => {
    const w = await open('text');
    await w.click(name);
    for (let i = 0; i < 3; i += 1) await w.next();
    await w.act(() => fireEvent.click(w.field(ACK)));
    await w.next();
    const block = w.code(AXOLOTL).split('\ndatasets:\n')[1].split('\nlora_r:')[0];
    // A data_files entry would not be looked up in path's folder.
    expect(block).not.toContain('data_files');
    const [, location] = block.match(/^ {2}- path: (.*)$/m);
    expect(location.replace(/^"|"$/g, '')).toBe(`${mount}/formatted/${name}`);
  });
});

describe('Text LoRA wizard: number fields', () => {
  const toConfig = async () => {
    const w = await open('text');
    await w.click('train.jsonl');
    await w.next();
    await w.next();
    return w;
  };
  const problemOf = (w, label) => {
    const input = w.field(label);
    const id = input.getAttribute('aria-describedby');
    return id ? w.container.querySelector(`#${id}`)?.textContent : null;
  };

  it.each([
    ['Epochs', '20', ['', '0', '21', '2.5', '-1'], 'Enter a whole number from 1 to 20.'],
    ['Micro Batch Size', '8', ['', '0', '9', '1.5'], 'Enter a whole number from 1 to 8.'],
    ['Gradient Accumulation', '16', ['', '0', '17'], 'Enter a whole number from 1 to 16.'],
    ['Learning Rate', '1', ['', 'abc', '0', '2', '-1e-4', '1e', '0x1', 'Infinity'],
      'Enter a number above 0 and at most 1, for example 2e-5.'],
  ])('%s can be emptied; an unusable value blocks Next and says why at the field', async (label, good, bad, message) => {
    const w = await toConfig();
    for (const value of bad) {
      await w.type(label, value);
      expect(w.field(label).value, `"${value}" stays as typed`).toBe(value);
      expect(w.field(label).getAttribute('aria-invalid'), `"${value}"`).toBe('true');
      expect(problemOf(w, label), `"${value}"`).toBe(message);
      expect(w.screen.getByRole('alert').textContent).toBe(message);
      expect(w.nextButton().disabled, `"${value}"`).toBe(true);
      expect(w.text()).not.toMatch(/NaN|Infinity/);
    }
    await w.type(label, good);
    expect(w.field(label).hasAttribute('aria-invalid')).toBe(false);
    expect(w.field(label).hasAttribute('aria-describedby')).toBe(false);
    expect(w.screen.queryByRole('alert')).toBeNull();
    expect(w.nextButton().disabled).toBe(false);
    expect(w.con.all()).toEqual([]);
  });

  it('keeps an emptied field empty over Back and Next, still blocking', async () => {
    const w = await toConfig();
    await w.type('Micro Batch Size', '');
    expect(w.text()).toContain('— × 4 × 4 = —');
    await w.back();
    await w.next();
    expect(w.field('Micro Batch Size').value).toBe('');
    expect(w.nextButton().disabled).toBe(true);
  });

  it('hands over a learning rate in a form the config file reads', async () => {
    const w = await toConfig();
    await w.type('Learning Rate', ' .0001 ');
    await w.type('Epochs', '07');
    await w.next();
    await w.act(() => fireEvent.click(w.field(ACK)));
    await w.next();
    expect(w.code(AXOLOTL)).toContain('learning_rate: 0.0001\nnum_epochs: 7\n');
    expect(w.text()).toContain('LR=.0001 · 7 epochs');
  });
});

describe('Text LoRA wizard: GPU facts come from this host', () => {
  afterEach(() => { vi.useRealTimers(); });

  const statusWith = (change) => ({ 'GET /status': () => ({ ...status(), ...change }) });
  const toModel = async (overrides) => {
    const w = await open('text', overrides);
    await w.click('train.jsonl');
    await w.next();
    return w;
  };
  const toGpu = async (overrides) => {
    const w = await toModel(overrides);
    await w.next();
    await w.next();
    return w;
  };

  it('adds up the memory of the GPUs training takes', async () => {
    const w = await toModel();
    expect(w.text()).toContain('96 GiB in total on GPU 0, 1, 2, 3 ✓');
  });

  it('leaves out a GPU training does not take', async () => {
    const extra = { ...status().gpus[0], index: 4 };
    const w = await toModel(statusWith({ gpus: [...status().gpus, extra] }));
    expect(w.text()).toContain('96 GiB in total on GPU 0, 1, 2, 3 ✓');
  });

  it('blocks a model whose estimate is above what these GPUs have, and says why', async () => {
    const w = await toModel(statusWith({ gpus: status().gpus.slice(0, 2) }));
    expect(w.text()).toContain('48 GiB in total on GPU 0, 1 ✗');
    expect(w.nextButton().disabled).toBe(true);
    const select = w.field('Base model');
    expect(select.getAttribute('aria-invalid')).toBe('true');
    expect(w.container.querySelector(`#${select.getAttribute('aria-describedby')}`).textContent)
      .toContain('above the 48 GiB');
    await w.type('Base model', 'qwen2.5-7b-instruct');
    expect(w.nextButton().disabled).toBe(false);
  });

  it('claims no figure when the GPUs cannot be read', async () => {
    const w = await toModel(statusWith({ gpus: [], gpu_telemetry: { available: false, error: 'no driver' } }));
    expect(w.text()).toContain('GPU memory:unknown: GPU status could not be read');
    expect(w.text()).not.toMatch(/GiB in total|96 GiB via/);
    expect(w.nextButton().disabled).toBe(false);
  });

  it('does not block a model over a GPU that cannot be read', async () => {
    const w = await toModel(statusWith({ gpus: status().gpus.slice(0, 2),
      gpu_telemetry: { available: true, error: null, unreadable: [{ index: 2, error: 'lost' }, { index: 3, error: 'lost' }] } }));
    expect(w.text()).toContain('GPU memory:unknown: GPU 2, 3 cannot be read');
    expect(w.nextButton().disabled).toBe(false);
  });

  it('names what is running now, not a fixed list of services', async () => {
    const w = await toGpu(statusWith({ active_profile: 'inference-pair-a', running_services: ['vllm-pair-a'] }));
    const warning = () => w.container.querySelector('.warning-box').textContent;
    expect(warning()).toContain('Active now: inference-pair-a (running: vllm-pair-a).');
    expect(warning()).not.toMatch(/vllm-4gpu|vllm-embed/);
    expect(w.text()).toContain('Bridge A ━━━━━ Bridge B');
  });

  it.each([
    [{ active_profile: null, running_services: [] }, 'No loadout is active.'],
    [{ active_profile: 'training-lora-text', running_services: ['axolotl'] },
      'training-lora-text is active already (running: axolotl).'],
    [{ active_profile: 'idle', running_services: [] }, 'The idle loadout is active.Nothing has to be stopped first.'],
  ])('says so for %o', async (change, message) => {
    const w = await toGpu(statusWith(change));
    expect(w.container.querySelector('.warning-box').textContent).toContain(message);
  });

  it('says it cannot tell what is running when /status fails', async () => {
    const w = await toGpu({ 'GET /status': () => reply(500, { detail: { message: 'boom' } }) });
    expect(w.text()).toContain('What is running now could not be read.');
    expect(w.text()).not.toContain('No loadout is active.');
  });

  it('does not go on showing the last reading once /status stops answering', async () => {
    fakePollTimers();
    let down = false;
    const w = await toModel({
      'GET /status': () => (down ? reply(500, { detail: { message: 'boom' } }) : status()),
    });
    expect(w.text()).toContain('96 GiB in total');
    down = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await settle(w.api);
    expect(w.text()).toContain('unknown: GPU status could not be read');
    expect(w.text()).not.toContain('GiB in total');
    await w.next();
    await w.next();
    expect(w.text()).toContain('What is running now could not be read.');
    expect(w.text()).not.toContain('Active now');
  });

  it('takes the GPUs and the VRAM need of the loadout from /loadouts', async () => {
    const w = await toGpu({
      'GET /loadouts': () => ({ 'training-lora-text': { exclusive_gpus: ['0', '1'], vram_required_gb: 45 } }),
    });
    expect(w.text()).toContain('GPU 0, 1 · FSDP · needs 45 GiB free VRAM');
  });

  it('gives no VRAM figure when the loadout is not in the list', async () => {
    const w = await toGpu({ 'GET /loadouts': () => ({}) });
    expect(w.text()).toContain('GPU 0, 1, 2, 3 · FSDP');
    expect(w.text()).not.toMatch(/GiB free VRAM/);
  });
});

describe('Text LoRA wizard: checking a local file', () => {
  const check = async (w, content) => {
    const local = new File([content], 'mine.jsonl');
    await w.click(/Check a local/);
    await w.act(() => fireEvent.change(w.container.querySelector('input[type="file"]'), { target: { files: [local] } }));
  };

  it.each(['on this step', 'on the next step'])('a slow check does not undo a file picked meanwhile, %s', async (where) => {
    const w = await open('text');
    let finish;
    const slow = new File(['x'], 'slow.jsonl');
    slow.slice = () => ({ text: () => new Promise((resolve) => { finish = resolve; }) });
    await w.click('train.jsonl');
    await w.click(/Check a local/);
    await w.act(() => fireEvent.change(w.container.querySelector('input[type="file"]'), { target: { files: [slow] } }));
    if (where === 'on this step') {
      await w.click(/Browse/);
      await w.click('support chats: v2.jsonl');
    } else {
      await w.next();
    }
    await w.act(() => finish(JSON.stringify({ instruction: 'a', input: '', output: 'b' })));
    if (where === 'on the next step') await w.back();
    expect(w.text()).not.toContain('looks valid');
    expect(w.nextButton().disabled).toBe(false);
  });

  it('says to create the dataset folder when this host does not have it', async () => {
    const w = await open('text', { 'GET /api/storage/list': () => reply(404, { detail: 'Path not found' }) });
    expect(w.screen.getByRole('alert').textContent).toContain(`${DIR}/ does not exist on this host yet`);
  });

  it('does not call an empty file valid', async () => {
    const w = await open('text');
    await check(w, '\n');
    expect(w.text()).toContain('mine.jsonl has no rows.');
    expect(w.text()).not.toContain('looks valid');
  });

  it('shows what the check found also when the folder could not be listed', async () => {
    const w = await open('text', { 'GET /api/storage/list': () => reply(500, { detail: { message: 'no disk' } }) });
    expect(w.text()).toContain('Failed to load files: no disk');
    await check(w, '{"instruction": "a"}');
    expect(w.screen.getByRole('alert').textContent).toContain('Line 1: missing required fields');
  });

  it('says how much was checked, and that nothing is uploaded', async () => {
    const w = await open('text');
    await check(w, JSON.stringify({ instruction: 'a', input: '', output: 'b' }));
    expect(w.text()).toContain('It is not uploaded.');
    expect(w.text()).toContain('mine.jsonl looks valid in its first row,');
    expect(w.button(/Check a local/).textContent).toContain('●');
    expect(w.button(/Browse/).textContent).toContain('○');
    expect(w.nextButton().disabled).toBe(true);
  });
});

describe('Image LoRA wizard', () => {
  const toConfig = async () => {
    const w = await open('image');
    await w.next();
    await w.next();
    return w;
  };
  const toLaunch = async (w) => {
    await w.next();
    await w.next();
  };

  it('says where the images go instead of offering an upload', async () => {
    const w = await open('image');
    expect(w.text()).toContain('/data/datasets/images/tagged/10_myconcept/');
    expect(w.text()).not.toMatch(/MinIO|\/data\/training|Upload images/);
  });

  it('keeps the settings both ways and hands them over', async () => {
    const w = await toConfig();
    await w.type('LoRA Rank:', '16');
    await w.type('Training Steps:', '1500');
    await w.type('Learning Rate:', '2e-4');
    await w.type('Resolution:', '768');
    await w.next();
    expect(w.text()).not.toMatch(/remain available/);
    await w.back();
    await w.back();
    await w.back();
    await w.next();
    await w.next();
    expect(w.field('LoRA Rank:').value).toBe('16');
    expect(w.field('Training Steps:').value).toBe('1500');
    expect(w.field('Learning Rate:').value).toBe('2e-4');
    expect(w.field('Resolution:').value).toBe('768');
    await toLaunch(w);
    expect(w.container.querySelector('.summary-box').textContent)
      .toBe('Model: SDXL 1.0 (recommended)Rank: 16Steps: 1500LR: 2e-4Resolution: 768');
    expect(w.code(KOHYA)).toBe([
      'pretrained_model_name_or_path = "/models/checkpoints/sdxl-base/sd_xl_base_1.0.safetensors"',
      'resolution = "768,768"',
      '# delete the max_train_epochs line: it overrides max_train_steps',
      'max_train_steps = 1500',
      'learning_rate = 2e-4',
      'network_dim = 16',
    ].join('\n'));
    expect(w.code('Command to run on this host')).toContain('--config_file /configs/sdxl_lora.toml');
    expect(w.button('Launch Training').disabled).toBe(true);
    expect(w.con.all()).toEqual([]);
  });

  it.each([
    ['LoRA Rank:', '64', ['', '7', '129', '9.5'], 'Enter a whole number from 8 to 128.'],
    ['Training Steps:', '2000', ['', '99', '5001'], 'Enter a whole number from 100 to 5000.'],
    ['Learning Rate:', '3e-4', ['', 'fast', '0'], 'Enter a number above 0 and at most 1, for example 2e-5.'],
  ])('%s can be emptied; an unusable value blocks Continue and says why at the field', async (label, good, bad, message) => {
    const w = await toConfig();
    for (const value of bad) {
      await w.type(label, value);
      const input = w.field(label);
      expect(input.value, `"${value}"`).toBe(value);
      expect(input.getAttribute('aria-invalid'), `"${value}"`).toBe('true');
      expect(w.container.querySelector(`#${input.getAttribute('aria-describedby')}`).textContent).toBe(message);
      expect(w.screen.getByRole('alert').textContent).toBe(message);
      expect(w.nextButton().disabled, `"${value}"`).toBe(true);
    }
    await w.type(label, good);
    expect(w.screen.queryByRole('alert')).toBeNull();
    expect(w.field(label).hasAttribute('aria-invalid')).toBe(false);
    await toLaunch(w);
    expect(w.container.querySelector('.summary-box').textContent).toContain(good);
    expect(w.text()).not.toMatch(/NaN/);
    expect(w.con.all()).toEqual([]); // React reports a NaN value on console.error
  });

  it('gives no SDXL base path for SDXL Turbo', async () => {
    const w = await toConfig();
    await w.type('Base Model:', 'sdxl-turbo');
    await toLaunch(w);
    expect(w.code(KOHYA)).toContain('# pretrained_model_name_or_path = the path of your SDXL Turbo checkpoint');
    expect(w.code(KOHYA)).not.toContain('sd_xl_base_1.0');
  });

  it('hands over no SDXL config or command for SD 3.5', async () => {
    const w = await toConfig();
    await w.type('Base Model:', 'sd-3.5-medium');
    await toLaunch(w);
    expect(w.text()).toContain('No config for this model');
    expect(w.text()).toContain('Model: SD 3.5 Medium');
    expect(w.screen.queryByRole('region', { name: KOHYA })).toBeNull();
    expect(w.text()).not.toContain('sdxl_train_network.py');
  });
});

// Continue and Back take the button that was pressed off the page, and the
// keyboard focus with it: it goes to the new step's heading instead.
describe('keyboard focus follows the step', () => {
  // Presses a button the way a keyboard does: from the focused button.
  const press = async (w, button) => {
    button.focus();
    await w.act(() => fireEvent.click(button));
  };
  const focused = () => {
    const el = document.activeElement;
    return `${el.tagName} ${el.textContent}`;
  };

  it('Text LoRA: forward and back through every step', async () => {
    const w = await open('text');
    expect(focused()).toBe('H2 DATASET SOURCE'); // opening the wizard
    await w.click('train.jsonl');
    const forward = ['BASE MODEL', 'LoRA CONFIG', 'GPU ASSIGNMENT', 'READY TO LAUNCH'];
    for (const heading of forward) {
      if (heading === 'READY TO LAUNCH') await w.act(() => fireEvent.click(w.field(ACK)));
      await press(w, w.nextButton());
      expect(focused()).toBe(`H2 ${heading}`);
    }
    for (const heading of ['GPU ASSIGNMENT', 'LoRA CONFIG', 'BASE MODEL', 'DATASET SOURCE']) {
      await press(w, w.button(/^← Back$/));
      expect(focused()).toBe(`H2 ${heading}`);
    }
  });

  it('Image LoRA: forward and back through every step', async () => {
    const w = await open('image');
    expect(focused()).toBe('H2 DATASET');
    const forward = ['ANNOTATION (OPTIONAL)', 'TRAINING CONFIG', 'GPU ASSIGNMENT', 'LAUNCH'];
    for (const heading of forward) {
      await press(w, w.nextButton());
      expect(focused()).toBe(`H2 ${heading}`);
    }
    for (const heading of ['GPU ASSIGNMENT', 'TRAINING CONFIG', 'ANNOTATION (OPTIONAL)', 'DATASET']) {
      await press(w, w.button(/^← Back$/));
      expect(focused()).toBe(`H2 ${heading}`);
    }
  });

  it.each(['text', 'image'])('%s: a re-render of the same step leaves the focus alone', async (mode) => {
    const w = await open(mode);
    if (mode === 'text') await w.click('train.jsonl');
    await press(w, w.nextButton());
    if (mode === 'image') await press(w, w.nextButton());
    const field = w.field(mode === 'text' ? 'Base model' : 'LoRA Rank:');
    field.focus();
    await w.type(mode === 'text' ? 'Base model' : 'LoRA Rank:', mode === 'text' ? 'qwen2.5-7b-instruct' : '16');
    expect(document.activeElement).toBe(field);
  });
});
