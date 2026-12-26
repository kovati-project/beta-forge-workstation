// Choosing a training mode and going back both take the pressed button off the
// page: the keyboard focus goes to the new step's heading, and back to the button
// of the mode that was left. Never on page load.
import { StrictMode } from 'react';
import { act, fireEvent, render, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { Training } from '../../src/pages/Training';
import { createMockApi } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  el.focus();
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

describe.each([
  ['Text Model', /Image Model/],
  ['Image Model', /Text Model/],
])('Training, %s: the keyboard focus', (mode) => {
  const name = new RegExp(mode);

  it('goes to the step heading on opening and to the mode button on going back', async () => {
    const { container, api } = await renderPage('/training');
    const screen = within(container);
    expect(document.activeElement).toBe(document.body);
    for (let round = 0; round < 2; round += 1) {
      await click(api, screen.getByRole('button', { name }));
      expect(document.activeElement.tagName).toBe('H2');
      expect(document.activeElement.textContent).toMatch(/dataset/i);
      await click(api, screen.getByRole('button', { name: /Back to mode selection/ }));
      expect(document.activeElement).toBe(screen.getByRole('button', { name }));
    }
  });

  it('does the same under StrictMode', async () => {
    const api = createMockApi();
    window.fetch = api.fetch;
    globalThis.fetch = api.fetch;
    const { container } = render(<StrictMode><Training /></StrictMode>);
    const screen = within(container);
    expect(document.activeElement).toBe(document.body);
    await click(api, screen.getByRole('button', { name }));
    expect(document.activeElement.tagName).toBe('H2');
    await click(api, screen.getByRole('button', { name: /Back to mode selection/ }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name }));
  });

  it('is left alone when the page is opened again', async () => {
    const { container, api } = await renderPage('/training');
    const screen = within(container);
    await click(api, screen.getByRole('button', { name }));
    await click(api, screen.getByRole('button', { name: /Back to mode selection/ }));
    for (const route of ['#/dashboard', '#/training']) {
      await act(async () => { window.location.hash = route; });
      await settle(api);
    }
    expect(screen.getByRole('button', { name })).not.toBe(document.activeElement);
  });
});
