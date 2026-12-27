// Resources > Storage > one item (#682): what each type of store says about
// itself, values GET /api/storage/detail leaves out or cannot determine, and a
// late answer for an item that is no longer shown.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import * as d from '../../tools/mock-api/data.js';
import { renderPage, settle } from './helpers.jsx';

const DETAIL = 'GET /api/storage/detail';

const open = (type, patch = {}, name = 'thing') => renderPage(
  `/resources?tab=storage&detail=${type}:${name}`,
  { overrides: { [DETAIL]: () => ({ ...d.storageDetail(type, name), ...patch }) } },
);

const detail = (container) => container.querySelector('.storage-detail');
const meta = (container) => Object.fromEntries(
  [...container.querySelectorAll('.detail-meta-table tr')]
    .map((tr) => [...tr.cells].map((td) => td.textContent)),
);
const hardware = (container) => Object.fromEntries(
  [...container.querySelectorAll('.hw-field')].map((el) => [...el.children].map((c) => c.textContent)),
);
const tableRows = (container) => [...container.querySelectorAll('.detail-items-table tbody tr')]
  .map((tr) => [...tr.cells].map((td) => td.textContent));

const disk = d.storageDetail('minio', 'x').hardware;
// What the API sends when the data directory is on no partition it could read.
const UNKNOWN_DISK = {
  device: '—', mountpoint: '/', fstype: '—', total_human: '—', used_human: '—', free_human: '—', percent: 0,
};

describe('the disk the item is on', () => {
  it('is named without /dev/, with its sizes', async () => {
    const { container } = await open('minio');
    expect(hardware(container)).toEqual({
      Device: 'sda1', Mount: '/data', Filesystem: 'ext4', Total: '7.3 TiB', Used: '5.2 TiB', Free: '2.1 TiB',
    });
  });

  it.each([[95, 'vbar-red'], [75, 'vbar-amber'], [40, 'vbar-cyan']])(
    'with a used share of %s has the %s bar', async (percent, colour) => {
      const { container } = await open('minio', { hardware: { ...disk, percent } });
      expect(container.querySelector('.detail-hardware-card .vbar').classList.contains(colour)).toBe(true);
    });

  it('when unknown is dashes with no bar', async () => {
    const { container } = await open('minio', { hardware: UNKNOWN_DISK });
    expect(hardware(container)).toMatchObject({ Device: '—', Total: '—', Free: '—' });
    expect(container.querySelector('.detail-hardware-card .vbar')).toBeNull();
  });

  it('is left out when the answer has none', async () => {
    const { container } = await open('minio', { hardware: null });
    expect(container.querySelector('.detail-hardware-card')).toBeNull();
    expect(tableRows(container)).toHaveLength(1);
  });
});

describe('Qdrant collection', () => {
  const qdrant = (patch) => ({
    items: [],
    meta: {
      status: 'green', points_count: 1234567, segments_count: 4,
      vectors_config: { size: 768, distance: 'Cosine' }, distance: null, on_disk_payload: true, ...patch,
    },
  });

  it('shows its status, counts and vectors', async () => {
    const { container } = await open('qdrant', qdrant());
    expect(meta(container)).toEqual({
      Status: 'green', Points: (1234567).toLocaleString(), Segments: '4',
      'Vector size': '768', Distance: 'Cosine', 'On-disk payload': 'Yes',
    });
    expect(detail(container).textContent).toContain('Vector Collection Details');
    expect(detail(container).textContent).toContain('No item listing available for vector collections.');
  });

  it('shows a dash, not 0, for a point count Qdrant does not report', async () => {
    const { container } = await open('qdrant', qdrant({ points_count: null }));
    expect(meta(container).Points).toBe('—');
  });

  it('still shows 0 for the points and segments of an empty collection', async () => {
    const { container } = await open('qdrant', qdrant({ points_count: 0, segments_count: 0 }));
    expect(meta(container)).toMatchObject({ Points: '0', Segments: '0' });
  });

  it('with named vectors has no single size, and takes the distance beside them', async () => {
    const { container } = await open('qdrant', qdrant({
      vectors_config: { dense: { size: 768, distance: 'Cosine' } }, distance: 'Dot', on_disk_payload: false,
    }));
    expect(meta(container)).toMatchObject({ 'Vector size': '—', Distance: 'Dot', 'On-disk payload': 'No' });
  });

  it('leaves out the rows it has no value for', async () => {
    const { container } = await open('qdrant', {
      items: [], meta: { status: null, points_count: 5, vectors_config: null, on_disk_payload: null },
    });
    expect(meta(container)).toEqual({ Status: '—', Points: '5', Segments: '—' });
  });
});

describe('the other stores', () => {
  it.each([
    ['minio', { object_count: 3, total_size_human: '2.0 KiB' }, { Objects: '3', 'Total size': '2.0 KiB' }],
    ['minio', { object_count: 0, total_size_human: '0.0 B' }, { Objects: '0', 'Total size': '0.0 B' }],
    ['minio', {}, { Objects: '—', 'Total size': '—' }],
    ['postgres', { table_count: 0 }, { Tables: '0' }],
    ['postgres', {}, { Tables: '—' }],
    ['filesystem', { path: '/data/models', item_count: 2 }, { Path: '/data/models', Items: '2' }],
    ['filesystem', {}, { Path: '—', Items: '—' }],
  ])('%s with %j says %j', async (type, info, expected) => {
    const { container } = await open(type, { meta: info });
    expect(meta(container)).toEqual(expected);
  });

  it.each([
    ['minio', 'Bucket Info'],
    ['qdrant', 'Collection Info'],
    ['postgres', 'Database Info'],
    ['filesystem', 'Directory Info'],
  ])('the info card of a %s item is headed "%s"', async (type, heading) => {
    const { container } = await open(type, { meta: {} });
    expect(container.querySelector('.detail-meta-card__header').textContent).toBe(heading);
  });

  it('shows no info card when the answer has none', async () => {
    const { container } = await open('minio', { meta: null });
    expect(container.querySelector('.detail-meta-card')).toBeNull();
  });

  it.each(['minio', 'postgres', 'filesystem'])('an empty %s item says "No items found."', async (type) => {
    const { container } = await open(type, { items: [] });
    expect(detail(container).textContent).toContain('No items found.');
    expect(container.querySelector('.detail-items-table')).toBeNull();
  });

  it('lists objects with the day they changed, or a dash', async () => {
    const when = '2026-06-15T12:00:00';
    const { container } = await open('minio', { items: [
      { name: 'a.bin', size_human: '1.0 KiB', last_modified: when },
      { name: 'b.bin', last_modified: null },
    ] });
    expect(tableRows(container)).toEqual([
      ['a.bin', '1.0 KiB', new Date(when).toLocaleDateString()],
      ['b.bin', '—', '—'],
    ]);
  });

  it('says when only the largest objects of a bucket are listed', async () => {
    const items = Array.from({ length: 500 }, (_, i) => ({ name: `o${i}`, size_human: '1.0 B' }));
    const { container } = await open('minio', { items, meta: { object_count: 12345 } });
    expect(container.querySelector('.detail-limit').textContent)
      .toBe(`Showing the largest 500 of ${(12345).toLocaleString()} objects.`);
    expect(tableRows(container)).toHaveLength(500);
  });

  it('says nothing of the sort when every object is listed', async () => {
    const { container } = await open('minio');
    expect(container.querySelector('.detail-limit')).toBeNull();
  });

  it('lists database tables by name and size', async () => {
    const { container } = await open('postgres', { items: [{ name: 'users', size_human: '8.0 KiB' }] });
    expect(tableRows(container)).toEqual([['users', '8.0 KiB']]);
  });

  it('marks the directories among the files', async () => {
    const when = '2026-06-15T12:00:00';
    const { container } = await open('filesystem', { items: [
      { name: 'run-7', is_dir: true, size_human: '1.0 GiB', modified: when },
      { name: 'notes.txt', is_dir: false, size_human: '12.0 B', modified: null },
    ] });
    expect(tableRows(container)).toEqual([
      ['📁 run-7', '1.0 GiB', new Date(when).toLocaleDateString()],
      ['notes.txt', '12.0 B', '—'],
    ]);
  });
});

it('a late answer for the item left behind does not replace the one shown', async () => {
  let release;
  const slow = new Promise((r) => { release = r; });
  const answer = (name) => ({ ...d.storageDetail('minio', name), items: [{ name: `object-of-${name}` }] });
  const { container, api } = await renderPage('/resources?tab=storage&detail=minio:first', {
    overrides: {
      [DETAIL]: (req) => (req.query.get('name') === 'first' ? slow : answer(req.query.get('name'))),
    },
    wait: false,
  });
  await settle(api, { held: 1 });
  // Back and Forward change the address without leaving the detail view.
  await act(async () => { window.location.hash = '#/resources?tab=storage&detail=minio:second'; });
  await settle(api, { held: 1 });
  expect(detail(container).textContent).toContain('object-of-second');
  release(answer('first'));
  await settle(api);
  expect(detail(container).textContent).toContain('object-of-second');
  expect(detail(container).textContent).not.toContain('object-of-first');
});

it('the back button returns to the list', async () => {
  const { container, api } = await open('minio');
  await act(async () => {
    fireEvent.click(within(container).getByRole('button', { name: '← Storage' }));
  });
  await settle(api);
  expect(detail(container)).toBeNull();
  expect(window.location.hash).toBe('#/resources?tab=storage');
});
