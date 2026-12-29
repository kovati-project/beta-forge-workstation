// #304: after #257 qdrant/postgres/rembg/piper-tts/searxng listen on 127.0.0.1 only, so a
// {host}:port "Open" button is dead from a LAN browser. They get no button; apps with a
// Caddy hostname keep theirs.
// axolotl serves no page at all.
import { describe, expect, it } from 'vitest';
import { renderPage } from './helpers.jsx';

describe('Tools: Open button', () => {
  const hasOpen = (container, name) => {
    const card = container.querySelector(`#svc-${name}`);
    expect(card, `card for ${name}`).not.toBeNull();
    return [...card.querySelectorAll('button')].some((b) => /Open/.test(b.textContent));
  };

  it('is hidden for loopback-only services and kept for the others', async () => {
    const { container } = await renderPage('/tools');
    for (const name of ['qdrant', 'postgres', 'axolotl']) expect(hasOpen(container, name), name).toBe(false);
    for (const name of ['comfyui', 'grafana']) expect(hasOpen(container, name), name).toBe(true);
  });
});
