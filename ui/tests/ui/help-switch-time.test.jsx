// A loadout switch ends once `docker compose up -d` has started the new
// containers (loadout-manager main.py: _start_profile); vLLM and Whisper load
// their models after that, for minutes. The help said the switch took 30–120
// seconds and the banner cleared "when the new loadout is fully active".
// The voice task also left out inference-4gpu-large, which includes Whisper.
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { cleanup, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { HelpCommonTasks } from '../../src/components/help/sections/HelpCommonTasks';
import { HelpLoadout } from '../../src/components/help/sections/HelpLoadout';

// Relative to this file, not the working directory (see help-step-strong.test.jsx).
const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');

/** The built-in loadouts of profiles.yaml whose services include whisper. The
 * file's layout is fixed enough for lines: a profile is a 2-space key under
 * `profiles:`, its services a `    services:` list of `      - name` items. */
function whisperLoadouts() {
  const lines = readFileSync(resolve(repoRoot, 'loadout-manager/profiles.yaml'), 'utf8').split(/\r?\n/);
  const found = new Set();
  let profile = null;
  let inServices = false;
  for (const line of lines) {
    const key = line.match(/^ {2}([a-z0-9-]+):\s*$/);
    if (key) { profile = key[1]; inServices = false; continue; }
    if (/^ {4}services:/.test(line)) { inServices = true; continue; }
    if (/^ {4}\S/.test(line)) { inServices = false; continue; }
    const item = line.match(/^ {6}- ([a-z0-9-]+)\s*$/);
    if (inServices && item && item[1] === 'whisper') found.add(profile);
  }
  return [...found];
}

const text = (Section) => render(<MemoryRouter><Section /></MemoryRouter>).container.textContent;

afterEach(cleanup);

describe('help on how long a loadout switch takes', () => {
  it('Loadout help gives no fixed switch time and says the models load after the banner', () => {
    const t = text(HelpLoadout);
    expect(t).not.toMatch(/30\s*[–-]\s*120 seconds/);
    expect(t).not.toMatch(/fully active/);
    expect(t).toMatch(/ends once the new containers have started, not once their models are loaded/);
    expect(t).toMatch(/clears when the new loadout's containers have started; the models can need a few more minutes to load before they answer/);
  });

  it('Common Tasks says the model can need a few more minutes after the banner', () => {
    expect(text(HelpCommonTasks)).toMatch(
      /The model can need a few more minutes to load after the switching banner has gone before it answers/);
  });
});

describe('help on which loadouts include Whisper', () => {
  const withWhisper = whisperLoadouts();

  it('profiles.yaml is read', () => {
    expect(withWhisper).toContain('inference-4gpu');
    expect(withWhisper).toContain('inference-4gpu-large');
  });

  it('the voice task names every loadout with Whisper, and no other', () => {
    const t = text(HelpCommonTasks);
    const desc = t.match(/Activate a loadout that includes Whisper \(([^)]*)\)/)[1];
    for (const name of withWhisper) {
      // The Huihui loadouts are named as a group.
      if (name.startsWith('inference-huihui-')) expect(desc).toMatch(/a Huihui loadout/);
      else expect(desc).toMatch(new RegExp(`(^|[ ,])${name}(,|$| or)`));
    }
    const named = desc.split(/,\s*|\s+or\s+/).filter((n) => /^[a-z0-9-]+$/.test(n));
    for (const name of named) expect(withWhisper).toContain(name);
  });

  it('the loadout table says "with Whisper" exactly for the loadouts that include it', () => {
    const { container } = render(<MemoryRouter><HelpLoadout /></MemoryRouter>);
    const rows = [...container.querySelectorAll('.help-table tbody tr')];
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) {
      const name = row.querySelector('.help-code').textContent;
      const mentions = /Whisper/.test(row.lastElementChild.textContent);
      expect(mentions, name).toBe(withWhisper.includes(name));
    }
  });
});
