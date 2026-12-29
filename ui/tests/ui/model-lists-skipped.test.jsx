// api-models-one-bad: a model list names the entries it could not list (a link
// loop, a broken link, a folder it cannot read) and shows the rest. A model
// folder that cannot be read at all says so instead of the list.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import * as d from '../../tools/mock-api/data.js';
import { error } from '../../tools/mock-api/index.js';
import { renderPage } from './helpers.jsx';

const ROUTE = '/resources';
const LOOP = 'is a link that leads to itself or round in a loop';
const UNREADABLE = 'cannot be read; check its permissions on the workstation';
const VLLM_DIR = 'The vLLM model folder cannot be read, so its models cannot be listed or '
  + "changed. Check the folder's permissions on the workstation; the details are in the "
  + 'loadout-manager log';

const skippedLists = () => [...document.querySelectorAll('.skipped-entries')]
  .map((n) => [...n.querySelectorAll('li')].map((li) => li.textContent));
const section = (title) => [...document.querySelectorAll('.vllm-section')]
  .find((s) => s.querySelector('.vllm-section-header')?.textContent === title);

describe('model lists with entries left out', () => {
  it('names them and still lists the rest', async () => {
    await renderPage(ROUTE, {
      overrides: {
        'GET /api/models/vllm/local': () => ({ ...d.vllmLocal(), skipped: [{ name: 'loop', reason: LOOP }] }),
        'GET /api/models/local': () => ({ ...d.localModels(), skipped: [{ name: 'models/extra', reason: UNREADABLE }] }),
      },
    });
    expect(skippedLists()).toEqual([[`loop ${LOOP}`], [`models/extra ${UNREADABLE}`]]);
    expect(section('vLLM Models').textContent).toContain('qwen3.8-27b');
    expect(section('Local Models').textContent).toContain('run-7-final');
  });

  it('shows nothing extra when none are left out', async () => {
    await renderPage(ROUTE);
    expect(skippedLists()).toEqual([]);
  });

  it('says why when the vLLM model folder cannot be read', async () => {
    await renderPage(ROUTE, {
      overrides: {
        'GET /api/models/vllm/local': () => error(503, VLLM_DIR),
        'GET /api/models/local': () => error(503, VLLM_DIR),
      },
    });
    expect(section('vLLM Models').textContent).toContain(VLLM_DIR);
    expect(section('Local Models').textContent).toContain(VLLM_DIR);
    expect(screen.getByText('Local models could not be read')).toBeTruthy();
  });
});
