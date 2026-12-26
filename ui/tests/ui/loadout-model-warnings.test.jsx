// A loadout whose vLLM model slot leads nowhere would start and then fail. The
// switch dialog says so before anything is stopped (/loadouts model_warnings), and
// a warning only the POST /activate answer has is shown as a notice.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { loadouts, status } from '../../tools/mock-api/data.js';
import { pageText, renderPage, settle } from './helpers.jsx';

const WARNING = "vllm-pair-b has no model to load: the slot link 'current-b' does not exist. Set slot pair-b under Resources > Models";
const MESSAGE = `Switching to 'pair'. Warning: ${WARNING}`;

async function page({ listed = [], answered = [], active = null } = {}) {
  const view = await renderPage('/loadout', {
    overrides: {
      'GET /status': () => ({ ...status(), active_profile: active, running_services: [] }),
      'GET /loadouts': () => ({
        pair: { ...loadouts()['image-studio'], incompatible_with: [], active: false, model_warnings: listed },
      }),
      'POST /activate/pair': () => ({ message: MESSAGE, status: 'switching', skipped_services: [], model_warnings: answered }),
    },
  });
  const button = [...view.container.querySelectorAll('.profile-card button')].find((b) => b.textContent === 'Activate');
  fireEvent.click(button);
  await settle(view.api);
  return { ...view, posts: () => view.api.callsTo('/activate/pair', 'POST') };
}

describe('a loadout without a model', () => {
  it('asks first, also with no loadout running, and Cancel sends nothing', async () => {
    const t = await page({ listed: [WARNING] });
    const dialog = screen.getByRole('dialog', { name: 'Switch to "pair"?' });
    expect(dialog.textContent).toContain(WARNING);
    expect(dialog.textContent).not.toContain('This stops');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await settle(t.api);
    expect(t.posts()).toHaveLength(0);
  });

  it('still says which loadout is stopped, and goes on when told to', async () => {
    const t = await page({ listed: [WARNING], answered: [WARNING], active: 'inference-4gpu' });
    const dialog = screen.getByRole('dialog');
    expect(dialog.textContent).toContain(WARNING);
    expect(dialog.textContent).toContain('This stops the services of the active loadout "inference-4gpu" first.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Switch anyway' }));
    await settle(t.api);
    expect(t.posts()).toHaveLength(1);
    // Not told twice.
    expect(pageText(document.body)).not.toContain(MESSAGE);
  });

  it('shows a warning the list did not have yet', async () => {
    const t = await page({ answered: [WARNING] });
    expect(t.posts()).toHaveLength(1);
    await waitFor(() => expect(pageText(document.body)).toContain(MESSAGE));
  });

  it('asks nothing when the models are there and nothing runs', async () => {
    const t = await page();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(t.posts()).toHaveLength(1);
  });
});
