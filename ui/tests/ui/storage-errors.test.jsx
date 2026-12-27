// Resources > Storage when part of GET /api/storage/summary could not be read:
// the summary's `errors` ({source: message}) and a row's `error` are shown, so a
// backend that is down is not shown as "No ... collections found".
import { describe, expect, it } from 'vitest';
import { pageText, renderPage } from './helpers.jsx';
import * as d from '../../tools/mock-api/data.js';

function summaryWith(patch) {
  const base = d.storageSummary();
  return () => ({ ...base, ...patch, collections: { ...base.collections, ...patch.collections } });
}

describe('Resources > Storage: sources that could not be read', () => {
  it('says which backend could not be asked instead of "none found"', async () => {
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/storage/summary': summaryWith({
        collections: { minio: [], postgres: [] },
        errors: { minio: 'MinIO unavailable', postgres: 'Postgres unavailable' },
      }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: MinIO collections.*MinIO unavailable/);
    expect(text).toMatch(/Unavailable: PostgreSQL collections.*Postgres unavailable/);
    expect(text).not.toMatch(/No MinIO collections found/);
    expect(text).not.toMatch(/No PostgreSQL collections found/);
    // the sources that answered are still listed
    expect(text).toMatch(/docs/);
    expect(text).toMatch(/\/data\/models/);
  });

  it('still says "none found" for an empty source without an error', async () => {
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/storage/summary': summaryWith({ collections: { minio: [] } }) },
    });
    expect(pageText(container)).toMatch(/No MinIO collections found/);
    expect(container.querySelector('.storage-tab .unavailable')).toBeNull();
  });

  it('shows a partitions error, with the partitions that could be read', async () => {
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/storage/summary': summaryWith({
        errors: { partitions: 'Cannot read the usage of 1 mount(s); see the loadout-manager log' },
      }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: some partitions.*Cannot read the usage of 1 mount/);
    expect(container.querySelectorAll('.partition-card')).toHaveLength(2);
  });

  it('shows "Unavailable: partitions", not "No partition data", when none could be read', async () => {
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/storage/summary': summaryWith({
        partitions: [],
        errors: { partitions: "Cannot read the data directory's disk usage" },
      }) },
    });
    const text = pageText(container);
    expect(text).toMatch(/Unavailable: partitions.*disk usage/);
    expect(text).not.toMatch(/No partition data available/);
  });

  it('marks a row the API could not read', async () => {
    const base = d.storageSummary();
    const { container } = await renderPage('/resources?tab=storage', {
      overrides: { 'GET /api/storage/summary': summaryWith({ collections: {
        minio: [...base.collections.minio,
          { name: 'locked', object_count: 0, size_bytes: 0, size_human: '0.0 B', created: null,
            mountpoint: '/data', error: "Cannot list the bucket's objects" }],
      } }) },
    });
    const rows = [...container.querySelectorAll('.collection-row')];
    const locked = rows.find((tr) => tr.textContent.includes('locked'));
    expect(locked.querySelector('.row-error').textContent).toBe("Cannot list the bucket's objects");
    const ok = rows.find((tr) => tr.textContent.includes('datasets'));
    expect(ok.querySelector('.row-error')).toBeNull();
  });
});

describe('StorageDetail: an item the API could not read', () => {
  it('marks it in the items table', async () => {
    const detail = d.storageDetail('filesystem', 'datasets');
    detail.items = [
      { name: 'big', is_dir: true, size_human: '1.0 GiB', size_bytes: 1, modified: null,
        error: 'Cannot read the whole directory; the size is incomplete' },
      { name: 'ok.jsonl', is_dir: false, size_human: '1.0 KiB', size_bytes: 1, modified: null },
    ];
    const { container } = await renderPage('/resources?tab=storage&detail=filesystem:datasets', {
      overrides: { 'GET /api/storage/detail': () => detail },
    });
    const errors = [...container.querySelectorAll('.detail-items-table .row-error')];
    expect(errors.map((e) => e.textContent)).toEqual(
      ['Cannot read the whole directory; the size is incomplete']);
  });
});
