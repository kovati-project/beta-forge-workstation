// #268: a Dashboard service tile navigated to "/#/tools?focus=…", which under the
// HashRouter is the path "/", so the click landed back on the Dashboard; and the
// Tools card read the focus from window.location.search, which is always empty.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

describe('Dashboard service tiles (#268)', () => {
  it('are buttons that open the service, expanded, in Tools', async () => {
    const { container, api } = await renderPage('/dashboard');
    const grid = container.querySelector('.service-health-grid');
    const tile = within(grid).getByRole('button', { name: /^qdrant:/ });

    await act(async () => { fireEvent.click(tile); });
    await settle(api);

    expect(window.location.hash).toBe('#/tools?focus=qdrant');
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Tools');
    // The focused card is expanded; the others are not.
    const expanded = [...container.querySelectorAll('.service-card.expanded')];
    expect(expanded).toHaveLength(1);
    expect(expanded[0].querySelector('.service-card-row').textContent).toMatch(/qdrant/);
  });

  it('are ordered by category, inference first', async () => {
    const { container } = await renderPage('/dashboard');
    const names = [...container.querySelectorAll('.service-tile-name')].map((n) => n.textContent);
    expect(names.length).toBeGreaterThan(3);
    const firstNonInference = names.findIndex((n) => !/^(vllm-|open-webui$)/.test(n));
    const lastInference = names.map((n) => /^(vllm-|open-webui$)/.test(n)).lastIndexOf(true);
    expect(lastInference).toBeLessThan(firstNonInference);
  });
});
