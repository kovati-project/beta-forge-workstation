// Settings -> Secrets: when each secret was last rotated (#580). No record reads
// "Not recorded", never "Never".
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { SecretsSection } from '../../src/components/SecretsSection';

const AT = '2026-03-04T05:06:07Z';
const WHEN = new Date(AT).toLocaleString();
const WARNING = 'Not every service confirmed recreated';

const json = (body) => ({ ok: true, status: 200, json: async () => body });
const secret = (key, last_rotated = null, all_services_recreated = null) => ({
  key, last_rotated, all_services_recreated,
  rotation_record: last_rotated ? 'recorded' : 'not_recorded', affects: [], rotatable: true,
});
const cell = async (key) => (await screen.findByText(key)).closest('tr').querySelector('.last-rotated');

function listing(...secrets) {
  globalThis.fetch = window.fetch = vi.fn(async () => json({ secrets }));
  render(<SecretsSection />);
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('last rotated', () => {
  it('reads "Not recorded" without a record, and says that is not "never"', async () => {
    listing(secret('WEBUI_SECRET_KEY'));
    expect((await cell('WEBUI_SECRET_KEY')).textContent).toBe('Not recorded');
    const hint = document.querySelector('.rotation-hint').textContent.replace(/\s+/g, ' ');
    expect(hint).toContain('"Not recorded" does not mean never rotated');
  });

  it('says the value can have changed since, and how the warning clears', async () => {
    listing(secret('WEBUI_SECRET_KEY', AT, false));
    await cell('WEBUI_SECRET_KEY');
    const hint = document.querySelector('.rotation-hint').textContent.replace(/\s+/g, ' ');
    for (const part of ['hand edit of docker/.env', 'scripts/init-secrets.sh', 'restore from a backup',
      'value can have changed since the time shown', `"${WARNING}" also shows while a rotation is still`,
      'otherwise only a later rotation that recreates them all clears it']) {
      expect(hint).toContain(part);
    }
  });

  it('shows the recorded time, and warns only when a service may be behind', async () => {
    listing(secret('WEBUI_SECRET_KEY', AT, true), secret('MINIO_ROOT_PASSWORD', AT, false));
    const done = await cell('WEBUI_SECRET_KEY');
    expect(done.textContent).toBe(WHEN);
    expect(done.querySelector('time').getAttribute('dateTime')).toBe(AT);
    expect((await cell('MINIO_ROOT_PASSWORD')).textContent).toBe(WHEN + WARNING);
  });

  it('shows the new time after a rotation', async () => {
    let rotated = false;
    globalThis.fetch = window.fetch = vi.fn(async (url) => {
      if (url.endsWith('/rotate')) {
        rotated = true;
        return json({ status: 'rotated', key: 'WEBUI_SECRET_KEY', services: [] });
      }
      return json({ secrets: [rotated ? secret('WEBUI_SECRET_KEY', AT, true) : secret('WEBUI_SECRET_KEY')] });
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<SecretsSection />);
    fireEvent.click(await screen.findByRole('button', { name: 'Rotate' }));
    await vi.waitFor(async () => expect((await cell('WEBUI_SECRET_KEY')).textContent).toBe(WHEN));
  });
});
