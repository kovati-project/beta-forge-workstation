// The API's vram_*_gb figures are GiB (NVML bytes / 1024**3, api/gpu.py), and so is
// vram_required_gb. The labels next to them say GiB, not GB.
// So are ram_*_gb (psutil bytes / 1024**3, api/metrics.py), storage_used_tb is TiB
// (/ 1024**4) and the containers' memory_mb is MiB (cAdvisor bytes / 1024**2), #722.
import { act, fireEvent, render, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';
import { AppProvider } from '../../src/context/AppContext';
import { GpuCard } from '../../src/components/GpuCard';
import { Hotspots } from '../../src/components/Hotspots';
import { MonitorTiles } from '../../src/components/MonitorTiles';
import { ContainerHealthSection } from '../../src/components/ContainerHealthSection';
import { LoadoutEditor } from '../../src/components/LoadoutEditor';
import { HelpLoadout } from '../../src/components/help/sections/HelpLoadout';
import { HelpDashboard } from '../../src/components/help/sections/HelpDashboard';

// "10.5 / 24 GB", "10.5/24GB": a VRAM reading (24 GiB cards) still labelled GB.
// RAM and container memory are not GPU telemetry and are not checked here.
const VRAM_GB = /\d\s*(\/|of)\s*24(\.0)?\s*GB\b/;

const GPU = { index: 0, vram_used_gb: 10.5, vram_total_gb: 24, vram_free_gb: 13.5,
  utilization_pct: 40, temp_c: 55, power_w: 120 };

async function mount(ui, api = createMockApi()) {
  window.fetch = api.fetch;
  globalThis.fetch = api.fetch;
  captureConsole();
  const view = render(<AppProvider>{ui}</AppProvider>);
  await settle(api);
  return { api, ...view };
}

describe('VRAM labels say GiB', () => {
  it('on a GPU card', () => {
    const { container } = render(<GpuCard gpu={GPU} activeProfile={null} />);
    expect(pageText(container)).toMatch(/10\.5 \/ 24 GiB/);
    expect(pageText(container)).not.toMatch(VRAM_GB);
  });

  it('in Hotspots and the Monitor tiles', () => {
    const gpu = { available: true,
      GPU0: { vram_used_gb: 23.5, vram_total_gb: 24, utilization: 90, temp: 70, power_w: 200, active: true } };
    const system = { cpu_cores: [10, 20], cpu_load_pct: 15, ram_used_gb: 100, ram_total_gb: 512,
      storage_used_pct: 40 };
    const hs = render(<Hotspots gpu={gpu} system={system} containers={null} />);
    const hsText = pageText(hs.container);
    expect(hsText).toMatch(/23\.5 \/ 24 GiB/);
    expect(hsText).toMatch(/VRAM red under 1 GiB free/);
    expect(hsText).not.toMatch(VRAM_GB);
    hs.unmount();

    const tiles = render(
      <MemoryRouter><MonitorTiles gpu={gpu} system={system} containers={null} alerts={null} /></MemoryRouter>);
    expect(pageText(tiles.container)).toMatch(/23\.5 \/ 24 GiB/);
  });

  it('on the Monitor and Loadout pages', async () => {
    for (const route of ['/monitor', '/loadout']) {
      const { container, unmount } = await renderPage(route);
      const text = pageText(container);
      expect(text, route).toMatch(/GiB/);
      expect(text, route).not.toMatch(VRAM_GB);
      if (route === '/monitor') expect(text).toMatch(/VRAM usedGiBGPU 0[\d.]+ GiB/);
      // Sidebar GPU total and, on the Loadout page, each card's VRAM check.
      expect(text, route).toMatch(/4 GPUs · \d+ GiB/);
      expect(text, route).not.toMatch(/GPUs · \d+ GB\b/);
      if (route === '/loadout') {
        expect(text).toMatch(/~\d+ GiB · \d+ GiB avail/);
        expect(text).not.toMatch(/\d GB avail/);
      }
      unmount();
    }
  });

  it('on the Dashboard VRAM Used tile', async () => {
    const { container, unmount } = await renderPage('/dashboard');
    const tile = [...container.querySelectorAll('*')].find((el) => el.children.length === 0 && el.textContent === 'VRAM Used');
    expect(tile, 'VRAM Used tile').toBeTruthy();
    expect(pageText(tile.parentElement)).toMatch(/\d+ GiB/);
    unmount();
  });

  it('for the requirement in the loadout editor', async () => {
    const view = await mount(<LoadoutEditor onClose={() => {}} onSaved={() => {}} />);
    const dialog = within(view.container.ownerDocument.body);
    expect(dialog.getByLabelText('VRAM required (GiB)')).toBeTruthy();
  });

  it('in the text LoRA training steps', async () => {
    const { api, container } = await renderPage('/training', {
      overrides: { 'GET /loadouts': () => ({ 'training-lora-text': { exclusive_gpus: ['0', '1'], vram_required_gb: 90 } }) },
    });
    const click = async (name) => {
      await act(async () => { fireEvent.click(within(container).getByRole('button', { name })); });
      await settle(api);
    };
    await click(/Text Model/);
    await click('train.jsonl');
    await click(/^Next/);
    let text = pageText(container);
    expect(text).toMatch(/~\d+ GiB for QLoRA/);
    expect(text).toMatch(/96 GiB in total/);
    expect(text).not.toMatch(/\d GB\b/);
    await click(/^Next/);
    await click(/^Next/);
    text = pageText(container);
    expect(text).toMatch(/needs 90 GiB free VRAM/);
    expect(text).not.toMatch(/\d GB\b/);
  });

  it('in the Loadout and Dashboard help', () => {
    const loadout = pageText(render(<HelpLoadout />).container);
    expect(loadout).toMatch(/96 GiB total NVLink VRAM/);
    expect(loadout).toMatch(/48 GiB unified memory/);
    expect(loadout).not.toMatch(/\d GB\b/);
    const dashboard = pageText(render(<HelpDashboard />).container);
    expect(dashboard).toMatch(/24 GiB per A5500/);
    // RAM is psutil bytes / 1024**3: the help names GiB, not a GB figure.
    expect(dashboard).toMatch(/RAM — memory in use vs\. total, in GiB/);
    expect(dashboard).not.toMatch(/\d\s*(GB|TB)\b/);
  });
});

// "100 / 512 GB", "4.4 GB memory", "768 MB": a binary reading with a decimal label.
const DECIMAL_MEMORY = /\d\s*(MB|GB|TB)\b(?!\/s)/;

describe('RAM, storage and container memory labels say GiB, TiB and MiB', () => {
  const system = { cpu_cores: [10, 20], cpu_load_pct: 15, ram_used_gb: 100, ram_total_gb: 512,
    storage_used_pct: 40 };
  const containers = { available: true, containers: [
    { name: 'vllm-4gpu', memory_mb: 8192, cpu_percent: 150, restarts: 0, oom_killed: false },
    { name: 'grafana', memory_mb: 200, cpu_percent: 1, restarts: 0, oom_killed: false }] };

  it('on the Dashboard RAM and Data Storage tiles', async () => {
    const { container, unmount } = await renderPage('/dashboard');
    const tile = (label) => {
      const el = [...container.querySelectorAll('*')].find((e) => e.children.length === 0 && e.textContent === label);
      expect(el, label).toBeTruthy();
      return pageText(el.parentElement);
    };
    expect(tile('RAM')).toMatch(/\d+ GiB/);
    expect(tile('RAM')).not.toMatch(/\d GB\b/);
    expect(tile('Data Storage')).toMatch(/\d+\.\d TiB/);
    expect(tile('Data Storage')).not.toMatch(/\d TB\b/);
    unmount();
  });

  it('on the Monitor Host and Containers tiles', () => {
    const { container } = render(
      <MemoryRouter><MonitorTiles gpu={null} system={system} containers={containers} alerts={null} /></MemoryRouter>);
    const text = pageText(container);
    expect(text).toMatch(/RAM 100 \/ 512 GiB/);
    expect(text).toMatch(/8\.2 GiB memory in use/);   // (8192 + 200) MiB / 1024
    expect(text).toMatch(/8192 MiB/);                  // the container table
    expect(text).toMatch(/200 MiB/);
    expect(text).not.toMatch(DECIMAL_MEMORY);
  });

  it('on the Monitor Host tile, a dash for a data disk that could not be read', () => {
    const { container } = render(<MemoryRouter><MonitorTiles gpu={null}
      system={{ ...system, storage_used_pct: null }} containers={containers} alerts={null} /></MemoryRouter>);
    expect(pageText(container)).toMatch(/disk —%/);
  });

  it('in the container table', () => {
    const text = pageText(render(<ContainerHealthSection containers={containers} />).container);
    expect(text).toMatch(/8192 MiB/);
    expect(text).not.toMatch(DECIMAL_MEMORY);
  });

  it('in Hotspots top containers', () => {
    const text = pageText(render(<Hotspots gpu={null} system={system} containers={containers} />).container);
    expect(text).toMatch(/8\.0 GiB/);
    expect(text).toMatch(/200 MiB/);
    expect(text).not.toMatch(DECIMAL_MEMORY);
  });

  it('on the Monitor page', async () => {
    const { container, unmount } = await renderPage('/monitor');
    const text = pageText(container);
    expect(text).toMatch(/RAM [\d.]+ \/ [\d.]+ GiB/);
    expect(text).toMatch(/[\d.]+ GiB memory in use/);
    expect(text).not.toMatch(DECIMAL_MEMORY);
    unmount();
  });
});
