// A render error must not blank the whole app: the page boundary keeps the shell (sidebar,
// top bar) up and shows the message with a reload button; the top-level boundary does the
// same for anything outside a page.
import { act, fireEvent, render, within } from '@testing-library/react';
import { MemoryRouter, Link, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { ErrorBoundary, PageBoundary } from '../../src/components/ErrorBoundary.jsx';
import { captureConsole, pageText, renderPage, settle } from './helpers.jsx';

// The Help page is replaced by a component that throws; every other page is real.
vi.mock('../../src/pages/Help.jsx', () => ({
  Help: () => { throw new Error('help exploded'); },
}));

function Thrower({ message = 'boom' }) {
  throw new Error(message);
}

describe('ErrorBoundary', () => {
  it('shows the error message and a Reload button instead of rendering nothing', async () => {
    const con = captureConsole();
    const onReload = vi.fn();
    const { container } = render(<ErrorBoundary onReload={onReload}><Thrower message="kaboom" /></ErrorBoundary>);
    const alert = within(container).getByRole('alert');
    expect(alert.textContent).toMatch(/failed to render/);
    expect(alert.textContent).toMatch(/kaboom/);
    await act(async () => { fireEvent.click(within(container).getByRole('button', { name: 'Reload' })); });
    expect(onReload).toHaveBeenCalledTimes(1);
    // React logs the error, and so does the boundary
    expect(con.all().some((m) => m.includes('Render error:'))).toBe(true);
  });

  it('renders its children when nothing throws', () => {
    captureConsole();
    const { container } = render(<ErrorBoundary><p>fine</p></ErrorBoundary>);
    expect(container.textContent).toBe('fine');
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it('PageBoundary clears the error when the route changes', async () => {
    captureConsole();
    const { container } = render(
      <MemoryRouter initialEntries={['/bad']}>
        <nav><Link to="/good">good</Link></nav>
        <PageBoundary>
          <Routes>
            <Route path="/bad" element={<Thrower message="bad page" />} />
            <Route path="/good" element={<p>good page</p>} />
          </Routes>
        </PageBoundary>
      </MemoryRouter>,
    );
    expect(container.querySelector('[role="alert"]').textContent).toMatch(/bad page/);
    await act(async () => { fireEvent.click(within(container).getByText('good')); });
    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(container.textContent).toMatch(/good page/);
  });
});

describe('the app when a page throws', () => {
  it('keeps the sidebar and top bar, shows the error, and recovers on navigation', async () => {
    const { container, api } = await renderPage('/help');
    // shell still standing
    expect(container.querySelector('.shell')).not.toBeNull();
    expect(container.querySelector('.sidebar')).not.toBeNull();
    expect(container.querySelector('.topbar-page-name').textContent).toBe('Help');
    // the error, not a blank page
    const alert = container.querySelector('.main-content [role="alert"]');
    expect(alert.textContent).toMatch(/This page failed to render/);
    expect(alert.textContent).toMatch(/help exploded/);
    expect(within(alert).getByRole('button', { name: 'Reload' })).toBeTruthy();

    // the sidebar still navigates, and the next page renders normally
    const nav = [...container.querySelectorAll('.sidebar a')].find((a) => a.textContent === 'Tools');
    await act(async () => { fireEvent.click(nav); });
    await settle(api); // the Tools page is loaded lazily (#287)
    expect(container.querySelector('.main-content [role="alert"]')).toBeNull();
    expect(pageText(container.querySelector('.main-content'))).toMatch(/Service Catalog/);
    expect(api.unmocked).toEqual([]);
  });
});
