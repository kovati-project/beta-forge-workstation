import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The dev server runs on :5173 but the backend only accepts browser writes whose
// Origin is one of its own (FR-03). Present the proxied requests as coming from
// the backend's own origin instead of widening the backend's allowlist.
const BACKEND = 'http://localhost:8800';
const proxy = { target: BACKEND, headers: { Origin: BACKEND } };

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': proxy,
      '/status': proxy,
      '/loadouts': proxy,
      '/activate': proxy,
      '/stop': proxy,
      '/health': proxy,
    }
  },
  build: {
    outDir: '../loadout-manager/static',
    emptyOutDir: true,
  }
});
