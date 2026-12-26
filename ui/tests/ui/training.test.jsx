// The Training workflows against a training API that cannot run jobs yet (#267):
// /api/training/start, /stop and /export answer 501, so Launch must not switch
// loadouts first, must not fake a live job, and Stop must not claim to have stopped.
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { TextLoRA5Launch } from '../../src/components/TextLoRA5Launch';
import { TextLoRAWorkflow } from '../../src/components/TextLoRAWorkflow';
import { ImageLoRAWorkflow } from '../../src/components/ImageLoRAWorkflow';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { TEXT_LORA_INITIAL } from '../../src/utils/trainingConfig';
import { textRequest } from '../../src/utils/trainingHandover';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';

const NOTICE = /Training jobs are not supported from the UI yet/;

async function mount(ui) {
  const api = createMockApi();
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  captureConsole();
  const view = render(<AppProvider>{ui}</AppProvider>);
  await settle(api);
  return { api, ...view };
}

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

const textValues = {
  ...TEXT_LORA_INITIAL,
  dataset_path: '/data/datasets/text/formatted/a.jsonl',
  base_model: 'qwen2.5-7b-instruct',
  lora_r: 16,
  lora_alpha: 32,
  learning_rate: '2e-4',
};

describe('Text LoRA launch', () => {
  it('keeps Start Training disabled with a notice and never activates a loadout', async () => {
    const onLaunchSuccess = vi.fn();
    const { api, container } = await mount(
      <TextLoRA5Launch values={textValues} onBack={() => {}} onLaunchSuccess={onLaunchSuccess} />
    );
    expect(pageText(container)).toMatch(NOTICE);
    const start = within(container).getByRole('button', { name: /Start Training/ });
    expect(start.disabled).toBe(true);

    await click(api, start);
    expect(api.calls.filter((c) => c.path.startsWith('/activate'))).toEqual([]);
    expect(api.callsTo('/api/training/start')).toEqual([]);
    expect(onLaunchSuccess).not.toHaveBeenCalled();
  });
});

describe('Image LoRA launch', () => {
  it('does not report success (and so open a live view) without a backend job', async () => {
    const onSuccess = vi.fn();
    const { api, container } = await mount(<ImageLoRAWorkflow onSuccess={onSuccess} onBack={() => {}} />);
    for (let i = 0; i < 4; i += 1) {
      await click(api, within(container).getByRole('button', { name: /Continue/ }));
    }
    expect(pageText(container)).toMatch(NOTICE);
    const launch = within(container).getByRole('button', { name: /Launch Training/ });
    expect(launch.disabled).toBe(true);

    await click(api, launch);
    expect(onSuccess).not.toHaveBeenCalled();
    expect(api.calls.filter((c) => c.path.startsWith('/activate'))).toEqual([]);
  });
});

describe('Live training view', () => {
  it('stays and says the run was not stopped when Stop gets 501', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const onStop = vi.fn();
    const { api, container } = await mount(
      <LiveTrainingView mode="text" config={{ ...textRequest(textValues), job: {} }} onStop={onStop} />
    );
    // The view reads the request's own keys.
    expect(pageText(container)).toMatch(/Training: qwen2\.5-7b-instruct · LoRA rank 16/);
    expect(pageText(container)).toMatch(/epoch — \/ 3/);
    expect(pageText(container)).toMatch(/LR:0\.0002/);
    await click(api, within(container).getByRole('button', { name: /Stop Training/ }));
    expect(api.callsTo('/api/training/stop', 'POST')).toHaveLength(1);
    expect(onStop).not.toHaveBeenCalled();
    expect(pageText(container)).toMatch(/The run was not stopped\. Cannot stop a training job from the API\./);
  });
});

describe('Training page', () => {
  it('does not poll /api/training/status (it reports containers, not jobs)', async () => {
    const { api, container } = await renderPage('/training');
    expect(pageText(container)).toMatch(/Choose a Training Workflow/);
    expect(api.callsTo('/api/training/status')).toEqual([]);
  });
});

describe('Text LoRA dataset upload', () => {
  const upload = async (api, container, rows) => {
    const content = rows.map((r) => JSON.stringify(r)).join('\n');
    const file = new File([content], 'mine.jsonl', { type: 'application/jsonl' });
    // jsdom's Blob has no text(); the component reads the file with it.
    file.text = async () => content;
    await act(async () => { within(container).getByRole('button', { name: /Check a local .jsonl file/ }).click(); });
    const input = container.querySelector('input[type="file"]');
    await act(async () => { fireEvent.change(input, { target: { files: [file] } }); });
    await settle(api);
  };

  it('lists no record count: the storage listing has none', async () => {
    const { container } = await mount(<TextLoRAWorkflow onBack={() => {}} />);
    expect([...container.querySelectorAll('.files-table th')].map((th) => th.textContent))
      .toEqual(['Name', 'Modified']);
  });

  it('shows when a file changed as a date, not as the seconds the API sends', async () => {
    const { container } = await mount(<TextLoRAWorkflow onBack={() => {}} />);
    expect(container.querySelector('.files-table tbody tr td:last-child').textContent)
      .toBe(new Date(1763632800 * 1000).toLocaleString());
  });

  it('accepts Alpaca rows with an empty input', async () => {
    const { api, container } = await mount(<TextLoRAWorkflow onBack={() => {}} />);
    await upload(api, container, [
      { instruction: 'Say hi', input: '', output: 'hi' },
      { instruction: 'Add', input: '1 2', output: '3' },
    ]);
    expect(pageText(container)).not.toMatch(/missing required fields/);
    expect(pageText(container)).toMatch(/Say hi/);
  });

  it('still rejects a row with no input field', async () => {
    const { api, container } = await mount(<TextLoRAWorkflow onBack={() => {}} />);
    await upload(api, container, [{ instruction: 'Say hi', output: 'hi' }]);
    expect(pageText(container)).toMatch(/Line 1: missing required fields \(input\)/);
  });

  it('does not select the bare file name as a dataset path', async () => {
    const { api, container } = await mount(<TextLoRAWorkflow onBack={() => {}} />);
    await upload(api, container, [{ instruction: 'Say hi', input: 'x', output: 'hi' }]);
    const next = within(container).getByRole('button', { name: /Next/ });
    expect(next.disabled).toBe(true);
    expect(pageText(container)).toMatch(/uploading is not supported yet/);
  });
});
