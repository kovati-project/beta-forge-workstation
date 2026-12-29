// Expose > MCP servers: a test result stays until its own timer, not an older
// test's; no timer of the panel outlives it; busy buttons keep the focus.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buttonState, fakePollTimers, renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';
import * as d from '../../tools/mock-api/data.js';
import * as clipboard from '../../src/utils/clipboard';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const RESULT_MS = 10000;
const TEST = '/api/mcp/test';

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};

async function open(overrides) {
  const view = await renderPage('/expose', { overrides });
  const card = (name = 'mcp-filesystem') => [...view.container.querySelectorAll('.mcp-card')]
    .find((c) => c.textContent.includes(name));
  const testButton = (name) => within(card(name)).getByRole('button', { name: /^(Test|Testing…)$/ });
  const result = (name) => card(name).querySelector('.test-result')?.textContent ?? null;
  const toggle = (name) => card(name).querySelector('.toggle-btn');
  return { ...view, card, testButton, result, toggle };
}

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

const advance = async (ms) => {
  await act(async () => { vi.advanceTimersByTime(ms); });
};

describe('Expose > MCP servers: test results', () => {
  it("an older test's timer does not clear a newer result", async () => {
    fakePollTimers();
    let n = 0;
    const t = await open({
      [`POST ${TEST}`]: (r) => {
        n += 1;
        return n === 1 ? d.mcpTest(r.query.get('name')) : reply(502, { detail: 'second test failed' });
      },
    });
    await click(t.api, t.testButton());
    expect(t.result()).toMatch(/up on port 3100/);

    await advance(6000);
    await click(t.api, t.testButton());
    expect(t.result()).toMatch(/second test failed/);

    // The first test's timer was due here.
    await advance(5000);
    expect(t.result()).toMatch(/second test failed/);

    // The second test's own timer clears it.
    await advance(RESULT_MS);
    expect(t.result()).toBeNull();
  });

  it('a new test drops the last result while it runs', async () => {
    const held = deferred();
    let n = 0;
    const t = await open({
      [`POST ${TEST}`]: (r) => {
        n += 1;
        return n === 1 ? d.mcpTest(r.query.get('name')) : held.promise;
      },
    });
    await click(t.api, t.testButton());
    expect(t.result()).toMatch(/up on port 3100/);
    await act(async () => { fireEvent.click(t.testButton()); });
    expect(t.result()).toBeNull();
    expect(t.testButton().textContent).toBe('Testing…');
    await act(async () => { held.resolve({ ...d.mcpTest('mcp-filesystem'), message: 'second' }); });
    await settle(t.api);
    expect(t.result()).toMatch(/second/);
  });

  it('clears its result timer on unmount', async () => {
    const t = await open();
    const set = vi.spyOn(globalThis, 'setTimeout');
    await click(t.api, t.testButton());
    expect(t.result()).toMatch(/up on port 3100/);
    const ids = set.mock.results
      .filter((_, i) => set.mock.calls[i][1] === RESULT_MS)
      .map((r) => r.value);
    expect(ids).toHaveLength(1);
    const cleared = vi.spyOn(globalThis, 'clearTimeout');
    t.unmount();
    expect(cleared.mock.calls.map((c) => c[0])).toContain(ids[0]);
  });

  it('a test that answers after unmount starts no timer', async () => {
    const held = deferred();
    const t = await open({ [`POST ${TEST}`]: () => held.promise });
    await act(async () => { fireEvent.click(t.testButton()); });
    t.unmount();
    const set = vi.spyOn(globalThis, 'setTimeout');
    await act(async () => { held.resolve(d.mcpTest('mcp-filesystem')); });
    await act(async () => { await new Promise((r) => { setTimeout(r, 50); }); });
    expect(set.mock.calls.filter((c) => c[1] === RESULT_MS)).toHaveLength(0);
  });
});

describe('Expose > MCP servers: a test result is announced', () => {
  it.each([
    ['success', (r) => d.mcpTest(r.query.get('name')), /up on port 3100/],
    ['failure', () => reply(502, { detail: 'no answer from the server' }), /no answer from the server/],
  ])('%s goes into a status region that was there before it', async (_, answer, said) => {
    const t = await open({ [`POST ${TEST}`]: answer });
    const regions = [...t.card('mcp-filesystem').querySelectorAll('[role="status"]')];
    expect(regions).toHaveLength(1);
    expect(regions[0].textContent).toBe('');
    await click(t.api, t.testButton());
    expect(regions[0].isConnected).toBe(true);
    expect(regions[0].textContent).toMatch(said);
  });
});

describe('Expose > MCP servers: busy buttons keep the focus', () => {
  it('Test is busy, not disabled, while its test runs; the other cards wait', async () => {
    const held = deferred();
    const t = await open({ [`POST ${TEST}`]: () => held.promise });
    const button = t.testButton();
    button.focus();
    await act(async () => { fireEvent.click(button); });
    expect(buttonState(button)).toBe('busy');
    expect(button.getAttribute('aria-busy')).toBe('true');
    expect(document.activeElement).toBe(button);
    expect(buttonState(t.testButton('mcp-fetch'))).toBe('disabled');
    // A click while busy sends nothing more.
    await act(async () => { fireEvent.click(button); });
    expect(t.api.callsTo(TEST, 'POST')).toHaveLength(1);

    await act(async () => { held.resolve(d.mcpTest('mcp-filesystem')); });
    await settle(t.api);
    expect(buttonState(button)).toBe('ready');
    expect(buttonState(t.testButton('mcp-fetch'))).toBe('ready');
  });

  it('the switch is busy, not disabled, while its stop runs', async () => {
    const STOP = '/api/services/mcp-filesystem/stop';
    const held = deferred();
    const t = await open({ [`POST ${STOP}`]: () => held.promise });
    const toggle = t.toggle();
    toggle.focus();
    await click(t.api, toggle);
    await act(async () => {
      fireEvent.click(within(screen.getByRole('dialog', { name: 'Stop mcp-filesystem?' }))
        .getByRole('button', { name: 'Stop' }));
    });
    expect(buttonState(toggle)).toBe('busy');
    expect(toggle.getAttribute('aria-busy')).toBe('true');
    await act(async () => { fireEvent.click(toggle); });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.api.callsTo(STOP, 'POST')).toHaveLength(1);

    await act(async () => { held.resolve({ status: 'stopping' }); });
    await settle(t.api);
    expect(buttonState(toggle)).toBe('ready');
  });
});

// Claude Code's .mcp.json names the transport "http"; it does not know "streamable_http".
describe('Expose > MCP servers: the config entries', () => {
  const entry = {
    type: 'http',
    url: 'http://mcp-filesystem:3100/mcp',
    headers: { Authorization: 'Bearer <MCP_FILESYSTEM_TOKEN from docker/.env>' },
  };
  const readBlob = (blob) => new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.readAsText(blob);
  });

  it('Copy gives the entry of its server', async () => {
    const copy = vi.spyOn(clipboard, 'copyText').mockResolvedValue(true);
    const t = await open();
    await click(t.api, within(t.card('mcp-filesystem')).getByRole('button', { name: 'Copy' }));
    expect(JSON.parse(copy.mock.calls[0][0])).toEqual(entry);
  });

  it('says by the export button what to change before use', async () => {
    const t = await open();
    expect(t.container.querySelector('.mcp-export-note')?.textContent).toBe(
      'Before use, put each token in place of its placeholder. Outside the Docker network, change the addresses too: see Help → Expose.',
    );
  });

  it('the export holds the same entry under mcpServers', async () => {
    const blobs = [];
    vi.spyOn(URL, 'createObjectURL').mockImplementation((b) => { blobs.push(b); return 'blob:mock'; });
    vi.spyOn(window.HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    const t = await open();
    await click(t.api, screen.getByRole('button', { name: 'Export config for Claude Code (.mcp.json)' }));
    const config = JSON.parse(await readBlob(blobs[0]));
    expect(config.mcpServers['kovati-filesystem']).toEqual(entry);
  });
});

// A busy switch is aria-disabled, not :disabled (it keeps the focus), so the
// styles that mark it as not clickable must match aria-disabled too.
describe('MCP switch styles', () => {
  const css = readFileSync(join(process.cwd(), 'src/components/MCPServersSection.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map((m) => ({ selectors: m[1].split(',').map((x) => x.trim()), body: m[2] }));

  it('a busy switch looks unavailable and does not light up on hover', () => {
    const off = rules.find((r) => r.selectors.includes('.toggle-btn[aria-disabled="true"]'));
    expect(off?.body).toMatch(/opacity\s*:/);
    expect(off?.body).toMatch(/cursor\s*:\s*not-allowed/);
    const hover = rules.filter((r) => r.selectors.some((x) => x.startsWith('.toggle-btn:hover')));
    expect(hover.length).toBeGreaterThan(0);
    for (const r of hover) {
      for (const x of r.selectors) expect(x).toContain(':not([aria-disabled="true"])');
    }
  });
});
