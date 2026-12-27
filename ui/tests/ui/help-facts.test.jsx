// What the Help pages say: no HTML entity shown as text, and how to reach the
// services that are not published on the network.
import { cleanup, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { pageText } from './helpers.jsx';
import { HelpExpose } from '../../src/components/help/sections/HelpExpose';

const modules = import.meta.glob('../../src/components/help/sections/*.jsx', { eager: true });
const sections = Object.entries(modules).map(([file, module]) => {
  const name = file.split('/').pop().replace('.jsx', '');
  return [name, module[name]];
});

afterEach(cleanup);

const textOf = (Section) => pageText(render(
  <MemoryRouter><Section onNavigate={() => {}} /></MemoryRouter>,
).container);

describe('Help pages', () => {
  // JSX decodes an entity in its own text, not in a JavaScript string.
  it.each(sections)('%s shows no raw HTML entity', (_, Section) => {
    expect(textOf(Section)).not.toMatch(/&(#\d+|#x[\da-f]+|[a-z]+);/i);
  });

  it('Expose says that Whisper and Piper are not at the LAN address', () => {
    const text = textOf(HelpExpose);
    expect(text).toContain('Whisper and Piper are not served at https://ai.local/v1.');
    expect(text).toContain('ssh -N -L 9099:127.0.0.1:9099 <user>@<workstation>');
    expect(text).toContain('use 5000 in both places for Piper');
  });

  it('the Claude Desktop steps give the tunnel and the token', () => {
    const { container } = render(<HelpExpose />);
    const list = [...container.querySelectorAll('h3')]
      .find((h) => h.textContent.includes('Claude Desktop')).nextElementSibling;
    const steps = pageText(list);
    expect(steps).toContain('ssh -N -L <port>:127.0.0.1:<port> <user>@<workstation>');
    expect(steps).toContain('http://127.0.0.1:<port>/mcp');
    expect(steps).toMatch(/token from docker\/\.env in place of the placeholder/);
    expect(steps).toContain('docs/runbooks/mcp-client-access.md');
  });
});
