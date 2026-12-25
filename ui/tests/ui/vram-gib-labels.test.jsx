// The API's vram_*_gb figures are GiB (NVML bytes / 1024**3, api/gpu.py), and so is
// vram_required_gb. The labels next to them say GiB, not GB.
import { render, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';
import { createMockApi } from '../../tools/mock-api/index.js';
import { AppProvider } from '../../src/context/AppContext';
import { GpuCard } from '../../src/components/GpuCard';
import { Hotspots } from '../../src/components/Hotspots';
import { MonitorTiles } from '../../src/components/MonitorTiles';
import { LoadoutEditor } from '../../src/components/LoadoutEditor';
import { TextLoRA2BaseModel } from '../../src/components/TextLoRA2BaseModel';
import { TextLoRA4GPU } from '../../src/components/TextLoRA4GPU';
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

  it('in the text LoRA training steps', () => {
    const noop = () => {};
    const gpuStep = render(<TextLoRA4GPU onNext={noop} onBack={noop} />);
    expect(pageText(gpuStep.container)).toMatch(/FSDP · \d+ GiB VRAM/);
    gpuStep.unmount();
    const model = render(<TextLoRA2BaseModel onNext={noop} onBack={noop} />);
    const text = pageText(model.container);
    expect(text).toMatch(/~\d+ GiB for QLoRA/);
    expect(text).toMatch(/96 GiB via training-lora-text/);
    expect(text).not.toMatch(/\d GB\b/);
  });

  it('in the Loadout and Dashboard help', () => {
    const loadout = pageText(render(<HelpLoadout />).container);
    expect(loadout).toMatch(/96 GiB total NVLink VRAM/);
    expect(loadout).toMatch(/48 GiB unified memory/);
    expect(loadout).not.toMatch(/\d GB\b/);
    expect(pageText(render(<HelpDashboard />).container)).toMatch(/24 GiB per A5500/);
  });
});
