// Appliance mode (#284): the backend reports KOVATI_OS_MODE in GET /status as
// `system_mode`, and the UI switches its workstation/appliance views on it.
// SET_SYSTEM_MODE used to be defined but never dispatched, so the UI was always
// in workstation mode.
import { describe, expect, it } from 'vitest';
import { pageText, renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';

const statusWith = (mode) => () => ({ ...d.status(), system_mode: mode });

describe('system mode from /status', () => {
  it('shows appliance mode in Settings and the sidebar when the backend reports it', async () => {
    const { container } = await renderPage('/settings', { overrides: { 'GET /status': statusWith('appliance') } });
    const text = pageText(container);
    expect(text).toMatch(/\[appliance\]/);
    expect(text).toMatch(/Managed Appliance/);
  });

  it('stays in workstation mode when the backend reports workstation', async () => {
    const { container } = await renderPage('/settings', { overrides: { 'GET /status': statusWith('workstation') } });
    const text = pageText(container);
    expect(text).toMatch(/\[workstation\]/);
    expect(text).not.toMatch(/Managed Appliance/);
  });

  it('ignores a missing or unknown value (older backend)', async () => {
    for (const mode of [undefined, 'kiosk']) {
      const { container, unmount } = await renderPage('/settings', { overrides: { 'GET /status': statusWith(mode) } });
      expect(pageText(container)).toMatch(/\[workstation\]/);
      unmount();
    }
  });
});
