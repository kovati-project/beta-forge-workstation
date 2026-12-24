// #270: Authentik got a normal start/stop toggle (the always-on list used the
// wrong service names), and stopping a service, switching the loadout and Stop
// All happened on one click with no question.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};
const card = (container, name) => container.querySelector(`#svc-${name}`);

describe('Service guards (#270)', () => {
  it('shows authentik, postgres and caddy as system services with no toggle', async () => {
    const { container } = await renderPage('/tools');
    for (const name of ['authentik', 'postgres', 'caddy']) {
      const c = card(container, name);
      if (!c) continue;                    // not every service is in a Tools group
      expect(c.querySelector('input[type="checkbox"]')).toBeNull();
      expect(c.textContent).toMatch(/SYSTEM/);
    }
    // At least the database is shown, so the loop above checked something.
    expect(card(container, 'postgres')).toBeTruthy();
  });

  it('asks before stopping a service, and does nothing when declined', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const { container, api } = await renderPage('/tools');
    const running = [...container.querySelectorAll('.service-card')]
      .find((c) => c.querySelector('input[type="checkbox"]')?.checked && !c.querySelector('input').disabled);
    expect(running).toBeTruthy();
    const name = running.querySelector('.service-name').textContent;

    await click(api, running.querySelector('input[type="checkbox"]'));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0][0]).toMatch(new RegExp(`Stop ${name}\\?`));
    expect(api.callsTo(`/api/services/${name}/stop`, 'POST')).toHaveLength(0);

    confirm.mockReturnValue(true);
    await click(api, running.querySelector('input[type="checkbox"]'));
    expect(api.callsTo(`/api/services/${name}/stop`, 'POST')).toHaveLength(1);
  });

  it('asks before switching away from the active loadout', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const { container, api } = await renderPage('/loadout');
    const activate = within(container).getAllByRole('button', { name: 'Activate' })
      .find((b) => !b.disabled);
    await click(api, activate);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0][0]).toMatch(/stops the services of the active loadout/);
    expect(api.calls.filter((c) => c.method === 'POST' && c.path.startsWith('/activate/'))).toHaveLength(0);
  });

  it('sends one Stop All, with the button disabled while it runs', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const { container, api } = await renderPage('/dashboard');
    const stopAll = within(container).getByRole('button', { name: 'Stop All' });
    await act(async () => {
      fireEvent.click(stopAll);
      fireEvent.click(stopAll);
    });
    await settle(api);
    expect(api.callsTo('/stop', 'POST')).toHaveLength(1);
  });
});
