// A refused Stop is not shown as a stop, and an assistant answer that arrives
// after the page was left is reported in a notice.
import { useState } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AppProvider } from '../../src/context/AppContext';
import { DialogProvider } from '../../src/components/Dialogs';
import { LiveTrainingView } from '../../src/components/LiveTrainingView';
import { createMockApi, error } from '../../tools/mock-api/index.js';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';
import { notices } from './dialogHelpers.jsx';

const button = (name) => screen.getByRole('button', { name });
const click = async (el) => { await act(async () => { fireEvent.click(el); }); };
const noticesOf = (kind) => [...document.querySelectorAll(`.notice-${kind} .notice-text`)].map((n) => n.textContent);

// A request that is answered when the test says so.
function held(result) {
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  return {
    reply: () => wait.then(() => result),
    release: async (api) => {
      await act(async () => { release(); });
      await settle(api);
    },
  };
}

describe('Stop on a training API that cannot stop jobs', () => {
  const REFUSAL = 'Cannot stop a training job from the API. Run the job inside its container.';
  const SAID = `The run was not stopped. ${REFUSAL}`;

  async function run() {
    const request = held(error(501, REFUSAL));
    const api = createMockApi({ overrides: { 'POST /api/training/stop': request.reply } });
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    captureConsole();
    const onStop = vi.fn();
    function Host() {
      const [shown, setShown] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setShown(false)}>leave</button>
          {shown && <LiveTrainingView mode="text" config={{ job: {} }} onStop={onStop} />}
        </>
      );
    }
    const view = render(<AppProvider><DialogProvider><Host /></DialogProvider></AppProvider>);
    await settle(api);
    await click(button(/Stop Training/));
    await click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Stop training' }));
    await settle(api, { held: 1 });
    return { api, request, onStop, ...view };
  }

  it('keeps the view and says the run was not stopped', async () => {
    const { api, request, onStop, container } = await run();
    await request.release(api);

    expect(onStop).not.toHaveBeenCalled();
    expect(pageText(container)).toContain(SAID);
    expect(screen.getByRole('alert').textContent).toContain(SAID);
    expect(button(/Stop Training/).disabled).toBe(false);
    expect(notices()).toEqual([]);
  });

  it('says it in a notice after the view is left', async () => {
    const { api, request, onStop } = await run();
    await click(button('leave'));
    await request.release(api);

    expect(onStop).not.toHaveBeenCalled();
    expect(noticesOf('error')).toEqual([SAID]);
  });
});

describe('an assistant answer', () => {
  const HEAD = 'The loadout assistant answered after you left the page, and its answer was not kept.';
  const ok = (tool, name) => ({ tool, args: { name }, ok: true, result: {} });
  const answer = (actions = [], proposals = []) => ({ reply: 'the reply text', actions, proposals });

  const CASES = [
    {
      what: 'that changed loadouts',
      result: answer([
        ok('create_loadout', 'night'), ok('update_loadout', 'night'),
        ok('update_loadout', 'day'), ok('update_loadout', 'week'),
        { tool: 'create_loadout', args: { name: 'bad' }, ok: false, result: { error: 'no' } },
      ]),
      kind: 'warning',
      notice: `${HEAD} It created loadout "night". It updated loadouts "day", "week". Something it tried to do failed.`,
    },
    {
      what: 'with proposals to confirm',
      result: answer(
        [ok('activate_loadout', 'night'), ok('stop_loadouts')],
        [{ id: 'p1', action: 'activate', name: 'night', summary: 's' },
          { id: 'p3', action: 'activate', name: 'night', summary: 'asked twice' }, { id: 'p2', action: 'stop', name: null, summary: 's' }],
      ),
      kind: 'warning',
      notice: `${HEAD} Not done without your confirmation: switching to loadout "night", stopping every service. `
        + 'Ask the assistant again if you still want it.',
    },
    { what: 'with only text', result: answer(), kind: 'info', notice: HEAD },
  ];

  async function run(result) {
    const request = held(result);
    const view = await renderPage('/loadout', { overrides: { 'POST /api/assistant/chat': request.reply } });
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Message to the loadout assistant'), { target: { value: 'hi' } });
    });
    await click(button('Send'));
    await settle(view.api, { held: 1 });
    return { ...view, request };
  }

  it.each(CASES)('$what: a notice if it arrives after the page was left', async ({ result, kind, notice }) => {
    const { api, request, con } = await run(result);
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api, { held: 1 });
    const reads = api.callsTo('/loadouts').length;

    await request.release(api);

    expect(notices()).toEqual([notice]);
    expect(noticesOf(kind)).toEqual([notice]);
    // The list's refresh is a no-op once the page is gone.
    expect(api.callsTo('/loadouts')).toHaveLength(reads);
    expect(con.unexpected()).toEqual([]);
  });

  it.each(CASES)('$what: no notice while the user stays', async ({ result }) => {
    const { api, request, container } = await run(result);
    await request.release(api);

    expect(pageText(container)).toContain('the reply text');
    expect(notices()).toEqual([]);
  });
});
