// A service group on the Tools page says whether it is open, not only with a triangle.
import { act, fireEvent, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderPage, settle } from './helpers.jsx';

describe('Service group header', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('is a button that reports whether its services are shown, without reading the triangle', async () => {
    const { container, api } = await renderPage('/tools');
    const group = container.querySelector('.service-group');
    const header = group.querySelector('.service-group-header');
    const name = header.querySelector('.group-name').textContent;
    // The name starts with the group, not with a triangle.
    expect(within(group).getByRole('button', { name: new RegExp(`^${name}`), expanded: true })).toBe(header);
    expect(header.querySelector('.group-arrow').getAttribute('aria-hidden')).toBe('true');
    expect(header.type).toBe('button');

    const click = async () => {
      await act(async () => { fireEvent.click(header); });
      await settle(api);
    };
    await click();
    expect(header.getAttribute('aria-expanded')).toBe('false');
    expect(group.querySelector('.service-group-content')).toBeNull();
    await click();
    expect(header.getAttribute('aria-expanded')).toBe('true');
    expect(group.querySelector('.service-group-content')).not.toBeNull();
  });
});
