// What the Help pages say: no HTML entity shown as text, and how to reach the
// services that are not published on the network.
import { cleanup, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { pageText } from './helpers.jsx';
import { HelpDashboard } from '../../src/components/help/sections/HelpDashboard';
import { HelpExpose } from '../../src/components/help/sections/HelpExpose';
import { HelpTools } from '../../src/components/help/sections/HelpTools';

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

  it('Dashboard names the deletes and restarts in the activity feed, and degraded in the top bar', () => {
    const text = textOf(HelpDashboard);
    expect(text).toContain('deletions of dataset and output files, Qdrant collections and backups (also ones that failed)');
    expect(text).toContain('service restarts from the Tools or Operations pages');
    expect(text).toContain('counts of running, error (including crash loops), degraded, paused, unknown and idle');
    expect(text).toContain('one count for those starting, restarting or stopping');
  });

  it('Tools promises no CPU or memory on a service card', () => {
    const text = textOf(HelpTools);
    expect(text).toContain('shows the image and the uptime (a dash where not known) and the recent log');
    expect(text).not.toMatch(/CPU and memory/);
  });

  it('Expose says that Whisper and Piper are not at the LAN address', () => {
    const text = textOf(HelpExpose);
    expect(text).toContain('Whisper and Piper are not served at https://ai.local/v1.');
    expect(text).toContain('ssh -N -L 9099:127.0.0.1:9099 <user>@<workstation>');
    expect(text).toContain('use 5000 in both places for Piper');
  });

  it('the Claude Code steps give the port, the tunnel and the command', () => {
    const { container } = render(<HelpExpose />);
    const heading = [...container.querySelectorAll('h3')].find((h) => h.textContent.includes('Claude Code'));
    const intro = heading.nextElementSibling;
    expect(pageText(intro)).toBe("Claude Desktop can't use these servers directly, because its config file only starts programs on the same computer.");
    const steps = pageText(intro.nextElementSibling);
    expect(steps).toContain('docs/runbooks/mcp-client-access.md');
    expect(steps).toContain('For mcp-browser and mcp-fetch the port is published on mcp-relay');
    expect(steps).toContain('ssh -N -L <port>:127.0.0.1:<port> <user>@<workstation>');
    expect(steps).toContain('claude mcp add --transport http <name> http://127.0.0.1:<port>/mcp --header "Authorization: Bearer <token>"');
    expect(steps).toContain("kept in Claude Code's own settings (~/.claude.json)");
  });
});
