// Settings > Backups: "Show more" in the history, and the schedule, which is shown
// with how to change it on the host and has no editor.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderPage, settle } from './helpers.jsx';
import { createMockApi, reply, sse } from '../../tools/mock-api/index.js';

const click = async (api, el) => {
  await act(async () => { fireEvent.click(el); });
  await settle(api);
};

// n runs, newest first, one a day back from 2026-11-28
const runs = (n) => Array.from({ length: n }, (_, i) => {
  const date = new Date(Date.UTC(2026, 10, 28 - i)).toISOString().slice(0, 10);
  return { id: `run-${i}`, date: `${date} 06:00`, size: '1 GB', status: 'success', failed: [], skipped: [] };
});

// The Backups section over `count` runs. `t.backups` is what the server has;
// `t.fail` makes the history answer 500; `t.hold()` holds the next history request
// until it is released, and `t.hold(true)` makes that one fail then.
async function open(count, overrides = {}) {
  const server = { backups: runs(count), fail: false, held: null };
  const view = await renderPage('/settings', {
    overrides: {
      'GET /api/backup/history': (r) => {
        if (server.fail) return reply(500, { detail: 'backup root unreadable' });
        const body = { backups: server.backups.slice(0, Number(r.query.get('n') || 10)) };
        if (!server.held) return body;
        const { wait, fails } = server.held;
        server.held = null;
        return wait.then(() => (fails ? reply(500, { detail: 'backup root unreadable' }) : body));
      },
      'DELETE /api/backup/run-0': () => {
        server.backups = server.backups.slice(1);
        return { status: 'deleted' };
      },
      'POST /api/backup/run': () => {
        server.backups = [{ ...runs(1)[0], id: 'new', date: '2026-11-29 06:00' }, ...server.backups];
        return sse(['✓ Backup complete']);
      },
      ...overrides,
    },
  });
  const section = view.container.querySelector('.backups-section');
  const q = within(section);
  return Object.assign(server, view, {
    section,
    heading: () => q.getByRole('heading', { level: 3 }),
    dates: () => [...section.querySelectorAll('.history-table td.date')].map((td) => td.textContent),
    cell: (row) => section.querySelectorAll('.history-table td.date')[row],
    more: () => q.queryByRole('button', { name: /Show more|Loading…/ }),
    showMore: async () => {
      const button = q.getByRole('button', { name: 'Show more' });
      button.focus();
      await click(view.api, button);
    },
    hold: (fails = false) => {
      let release;
      server.held = { fails, wait: new Promise((r) => { release = r; }) };
      return release;
    },
    queries: () => view.api.callsTo('/api/backup/history').map((c) => c.query),
    remove: async (date) => {
      await click(view.api, q.getByRole('button', { name: `Delete backup from ${date}` }));
      await click(view.api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    },
  });
}

describe('Settings > Backups history', () => {
  it('shows 10 runs and lists older ones with Show more, asking for one more than it shows', async () => {
    const t = await open(24);
    expect(t.dates()).toHaveLength(10);
    expect(t.heading().textContent).toBe('History (last 10)');

    await t.showMore();
    expect(t.dates()).toHaveLength(20);
    expect(t.heading().textContent).toBe('History (last 20)');
    expect(document.activeElement).toBe(t.more()); // still there: focus stays

    await t.showMore();
    expect(t.dates()).toHaveLength(24);
    expect(t.heading().textContent).toBe('History (all 24)');
    expect(t.more()).toBeNull();
    expect(document.activeElement).toBe(t.cell(20)); // the first row it added
    expect(t.queries()).toEqual(['?n=11', '?n=21', '?n=31']);
  });

  it('offers nothing more when 10 runs are all there are', async () => {
    const t = await open(10);
    expect(t.heading().textContent).toBe('History (all 10)');
    expect(t.more()).toBeNull();
  });

  it('focuses the heading when the runs are gone by the time Show more asks', async () => {
    const t = await open(11);
    t.backups = [];
    await t.showMore();
    expect(t.heading().textContent).toBe('History');
    expect(document.activeElement).toBe(t.heading());
  });

  it('keeps the length that was chosen after a delete and after a backup', async () => {
    const t = await open(24);
    await t.showMore();

    await t.remove('2026-11-28 06:00');
    expect(t.dates()).toHaveLength(20);
    expect(t.dates()[0]).toBe('2026-11-27 06:00');

    await click(t.api, within(t.section).getByRole('button', { name: 'Run Backup Now' }));
    await click(t.api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Run backup' }));
    expect(t.dates()).toHaveLength(20);
    expect(t.dates()[0]).toBe('2026-11-29 06:00');
  });

  it('keeps the rows when Show more fails, says so, and works when tried again', async () => {
    const t = await open(24);
    t.fail = true;
    await t.showMore();
    expect(within(t.section).getByRole('alert').textContent).toMatch(/older backups.*backup root unreadable/);
    expect(t.dates()).toHaveLength(10);
    expect(t.heading().textContent).toBe('History (last 10)');
    expect(document.activeElement).toBe(t.more());

    // the failed page is not taken as chosen
    t.fail = false;
    await t.remove('2026-11-28 06:00');
    expect(t.dates()).toHaveLength(10);
    expect(within(t.section).queryByRole('alert')).toBeNull();
    expect(t.section.textContent).not.toMatch(/older backups/);

    await t.showMore();
    expect(t.dates()).toHaveLength(20);
  });

  it('sends one request while it loads, and keeps the focus on the button', async () => {
    const t = await open(24);
    const release = t.hold();
    const button = t.more();
    button.focus();
    await act(async () => { fireEvent.click(button); });
    expect(button.textContent).toBe('Loading…');
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(button.disabled).toBe(false);
    await act(async () => { fireEvent.click(button); });
    await act(async () => { release(); });
    await settle(t.api);
    expect(t.queries()).toEqual(['?n=11', '?n=21']);
    expect(t.dates()).toHaveLength(20);
  });

  it('an older answer that arrives late does not bring back a deleted run', async () => {
    const t = await open(24);
    const release = t.hold();
    await act(async () => { fireEvent.click(t.more()); });
    await act(async () => {
      fireEvent.click(within(t.section).getByRole('button', { name: 'Delete backup from 2026-11-28 06:00' }));
    });
    await act(async () => {
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    });
    await settle(t.api, { held: 1 });
    await act(async () => { release(); });
    await settle(t.api);
    expect(t.dates()).toHaveLength(20);
    expect(t.dates()[0]).toBe('2026-11-27 06:00');
  });

  it('a slow re-read after a delete does not undo a later Show more', async () => {
    const t = await open(24);
    await act(async () => {
      fireEvent.click(within(t.section).getByRole('button', { name: 'Delete backup from 2026-11-28 06:00' }));
    });
    const release = t.hold(); // the history read that follows the delete
    await act(async () => {
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    });
    await settle(t.api, { held: 1 });
    await act(async () => { fireEvent.click(t.more()); });
    await settle(t.api, { held: 1 });
    await act(async () => { release(); });
    await settle(t.api);
    expect(t.queries()).toEqual(['?n=11', '?n=11', '?n=21']);
    expect(t.dates()).toHaveLength(20);
  });

  // Show more fails while the re-read after a delete is still loading.
  const failWhileRereading = async () => {
    const t = await open(24);
    const failMore = t.hold(true);
    await act(async () => { fireEvent.click(t.more()); });
    await act(async () => {
      fireEvent.click(within(t.section).getByRole('button', { name: 'Delete backup from 2026-11-28 06:00' }));
    });
    const answerReread = t.hold();
    await act(async () => {
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }));
    });
    await settle(t.api, { held: 2 });
    return { t, failMore, answerReread };
  };

  it('keeps the length of a re-read that answers after Show more has failed', async () => {
    const { t, failMore, answerReread } = await failWhileRereading();
    await act(async () => { failMore(); });
    await settle(t.api, { held: 1 });
    expect(t.section.textContent).toMatch(/older backups/);
    await act(async () => { answerReread(); });
    await settle(t.api);
    expect(t.dates()).toHaveLength(20);

    await click(t.api, within(t.section).getByRole('button', { name: 'Run Backup Now' }));
    await click(t.api, within(screen.getByRole('dialog')).getByRole('button', { name: 'Run backup' }));
    expect(t.queries().at(-1)).toBe('?n=21');
    expect(t.dates()).toHaveLength(20);
  });

  it('does not report a failed Show more when a re-read has already listed the runs', async () => {
    const { t, failMore, answerReread } = await failWhileRereading();
    await act(async () => { answerReread(); });
    await settle(t.api, { held: 1 });
    expect(t.dates()).toHaveLength(20);
    await act(async () => { failMore(); });
    await settle(t.api);
    expect(t.section.textContent).not.toMatch(/older backups/);
    expect(t.dates()).toHaveLength(20);
  });

  it('shows the whole message of a refused delete', async () => {
    const message = 'Backup run-0 is still being written by scripts/backup.sh on the host; '
      + 'wait until that run has finished, then delete it.';
    const t = await open(3, { 'DELETE /api/backup/run-0': () => reply(409, { detail: { message } }) });
    await t.remove('2026-11-28 06:00');
    expect(within(t.section).getByRole('alert').textContent).toBe(`Failed to delete backup: ${message}`);
    expect(t.dates()).toHaveLength(3);
  });
});

describe('Settings > Backups: a run dated in the future', () => {
  it('is listed with the note the API gives, and the other runs without one', async () => {
    const note = 'This run is dated in the future (the clock was ahead when it was written), '
      + 'so it is not counted as the last backup or for the overdue check.';
    const backups = [
      { ...runs(1)[0], id: 'ahead', date: '2027-03-01 06:00', future_dated: true, future_note: note },
      ...runs(2).map((r) => ({ ...r, future_dated: false, future_note: null })),
    ];
    const t = await open(0, { 'GET /api/backup/history': () => ({ backups }) });
    expect(t.dates()).toEqual(['2027-03-01 06:00', '2026-11-28 06:00', '2026-11-27 06:00']);
    const notes = [...t.section.querySelectorAll('.history-table tr')]
      .map((tr) => tr.querySelector('.future-note')?.textContent ?? null);
    expect(notes).toEqual([null, note, null, null]); // the header row, then the runs
  });
});

describe('Settings > Backups schedule', () => {
  it('says how to change it on the host', async () => {
    const t = await open(1);
    const change = t.section.querySelector('.schedule-change');
    expect(change.querySelector('code').textContent)
      .toBe("sudo BACKUP_ONCALENDAR='*-*-* 03:30:00' bash scripts/install-backup-timer.sh");
    expect(change.textContent).toMatch(/\(BACKUP_MODE\) stays as installed/);
  });
});

describe('mock API: backup history', () => {
  it('answers with at most n runs, like the backend', async () => {
    const api = createMockApi();
    const body = await (await api.fetch('/api/backup/history?n=2')).json();
    expect(body.backups).toHaveLength(2);
  });
});
