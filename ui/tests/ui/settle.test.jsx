// settle() (helpers.jsx) does not return while a live region has yet to get its text.
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { LiveStatus } from '../../src/components/LiveStatus';
import { settle } from './helpers';

describe('settle', () => {
  it('waits for a live region to get its text, however few quiet ticks it is given', async () => {
    const view = render(<LiveStatus>Saved</LiveStatus>);
    expect(view.getByRole('status').textContent).toBe('');

    await settle({ inflight: 0, calls: [] }, { ticks: 1 });

    expect(view.getByRole('status').textContent).toBe('Saved');
  });
});
