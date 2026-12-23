// Operations: Start Backup and Restart are admin-only (#216); the 403 reason is shown.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

const detail = "Admin only: sign in as a member of the 'authentik Admins' group or use an API key with scope 'admin'.";

async function refused(route, clicks) {
  const { container, api } = await renderPage('/operations', {
    overrides: { [`POST ${route}`]: () => reply(403, { detail }) },
  });
  for (const name of clicks) {
    const button = within(container).getAllByRole('button', { name }).find((b) => !b.disabled);
    await act(async () => { fireEvent.click(button); });
  }
  await settle(api);
  expect(api.callsTo(route)).toHaveLength(1);
  return container.querySelector('.error-banner').textContent;
}

describe('Operations actions refused for a non-admin', () => {
  it('Start Backup shows the server\'s reason', async () => {
    expect(await refused('/api/operations/backup', [/Maintenance/, 'Start Backup'])).toBe(detail);
  });

  it('Restart shows the server\'s reason', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    expect(await refused('/api/operations/restart-service', [/^Services/, 'Restart'])).toBe(detail);
  });
});
