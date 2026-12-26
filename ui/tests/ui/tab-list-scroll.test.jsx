// A tab strip that scrolls sideways shows its selected tab, and never moves the page.
import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { TabList } from '../../src/components/TabList';

const tabs = ['a', 'b', 'c'].map((id) => ({ id, label: id }));
const page = (active) => <TabList idBase="t" label="Tabs" tabs={tabs} active={active} onChange={() => {}} />;

it('scrolls the strip, on opening and on a new tab only', () => {
  // Tabs of 100 px in a strip of 150 px. jsdom has no layout: this is it.
  const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function box() {
    if (this.getAttribute('role') === 'tablist') return { left: 0, right: 150 };
    const left = 100 * tabs.findIndex((t) => t.id === this.textContent) - this.parentElement.scrollLeft;
    return { left, right: left + 100 };
  });
  const intoView = vi.spyOn(HTMLElement.prototype, 'scrollIntoView');
  try {
    const { rerender } = render(page('c'));
    const strip = screen.getByRole('tablist');
    expect(strip.scrollLeft).toBe(150);
    strip.scrollLeft = 20; // the user's own scrolling stays
    rerender(page('c'));
    expect(strip.scrollLeft).toBe(20);
    rerender(page('b'));
    expect(strip.scrollLeft).toBe(50);
    rerender(page('a'));
    expect(strip.scrollLeft).toBe(0);
    expect(intoView).not.toHaveBeenCalled();
  } finally {
    rect.mockRestore();
    intoView.mockRestore();
  }
});
