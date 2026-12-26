// A download is refused (507) when the model disk lacks the space; when the space
// could not be checked, the running download says so.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { reply } from '../../tools/mock-api/index.js';

const REFUSAL = 'Not enough free disk space to download org/big: it needs 52.5 GiB '
  + '(50.0 GiB of files plus a 2.5 GiB margin), and 10.0 GiB is free on the model disk';
const UNCHECKED = 'The download size or the free disk space could not be determined, so '
  + 'free space was not checked before the start';

async function start(overrides) {
  const view = await renderPage('/resources', { overrides });
  const q = within(view.container);
  await act(async () => {
    fireEvent.change(q.getByLabelText('Repo ID'), { target: { value: 'org/big' } });
  });
  await act(async () => {
    fireEvent.change(q.getByLabelText('Save as'), { target: { value: 'big' } });
  });
  await act(async () => { fireEvent.click(q.getByRole('button', { name: 'Download' })); });
  await settle(view.api);
  return { ...view, q };
}

describe('free disk space for a download', () => {
  it('shows the refusal with the GiB needed and free', async () => {
    const t = await start({
      'POST /api/models/vllm/download': () => reply(507, {
        detail: { message: REFUSAL, code: 'insufficient_storage' },
      }),
    });
    expect(t.q.getByRole('alert').textContent).toBe(REFUSAL);
    expect(t.q.queryByTestId('download-progress')).toBeNull();
  });

  it('says when the space was not checked', async () => {
    const { container } = await renderPage('/resources', {
      overrides: {
        'GET /api/models/vllm/download/status': () => ({
          status: 'running', repo_id: 'org/big', local_name: 'big', phase: 'listing',
          bytes_done: 0, bytes_total: null, percent: null, files: [], warnings: [UNCHECKED],
        }),
      },
    });
    expect(within(container).getByTestId('download-progress').textContent).toContain(UNCHECKED);
  });
});
