// The jumpbox IP setting was removed (#218): nothing read it.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { pageText, renderPage, settle } from './helpers.jsx';

describe('no jumpbox IP setting', () => {
  it('Settings > Network shows the network state without a jumpbox field', async () => {
    const { container, api } = await renderPage('/settings');
    expect(pageText(container)).toMatch(/Caddy Proxy/);
    expect(pageText(container)).not.toMatch(/jumpbox/i);
    expect(api.callsTo('/api/network', 'PATCH')).toEqual([]);
  });

  it('the wizard network step asks for no address and sends only enable_caddy', async () => {
    sessionStorage.setItem('setup_step', '3'); // 0-based: Network
    const { container, api } = await renderPage('/setup', {
      overrides: { 'GET /api/setup/status': () => ({ complete: false, source: 'none', flag_path: '/data/.setup-complete' }) },
    });
    expect(pageText(container)).toMatch(/Step 4: Network Configuration/);
    expect(pageText(container)).not.toMatch(/jumpbox/i);
    expect(within(container).queryByRole('textbox')).toBeNull();
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: /Continue/ })); });
    await settle(api);
    const [call] = api.callsTo('/api/setup/network', 'POST');
    expect(call.body).toEqual({ enable_caddy: true });
    expect(pageText(container)).toMatch(/Network configured successfully/);
  });
});
