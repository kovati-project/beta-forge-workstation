import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The dev server runs on :5173 but the backend only accepts browser writes whose
// Origin is one of its own (FR-03). Present the proxied requests as coming from
// the backend's own origin instead of widening the backend's allowlist.
const BACKEND = 'http://localhost:8800';
const proxy = { target: BACKEND, headers: { Origin: BACKEND } };

export default defineConfig({
  // Relative asset URLs: the same build works at http://<host>:8800/ and behind
  // Caddy at https://ai.local/loadout/ (the prefix is stripped before it reaches
  // the backend). API paths get the prefix at runtime: src/utils/basePath.js.
  base: './',
  plugins: [react()],
  server: {
    proxy: {
      '/api': proxy,
      '/status': proxy,
      '/loadouts': proxy,
      '/activate': proxy,
      '/stop': proxy,
      '/schedule': proxy,
      '/health': proxy,
    }
  },
  build: {
    outDir: '../loadout-manager/static',
    emptyOutDir: true,
  },
  // `npm run test:ui`. The older pure-helper tests in tests/*.test.mjs run under
  // `node --test` (npm run test:node) and are not picked up here.
  test: {
    environment: 'jsdom',
    include: ['tests/ui/**/*.test.{js,jsx}'],
    setupFiles: ['tests/ui/setup.js'],
    css: false,
    // Both before each test: restoreMocks undoes vi.spyOn, mockReset clears the
    // calls and overrides of vi.fn mocks (the ones in setup.js, for example).
    restoreMocks: true,
    mockReset: true,
    testTimeout: 15000,
    // Only with `npm run test:coverage` (CI); `npm run test:ui` measures nothing.
    // Vitest's tests only: what `node --test` covers in src/utils is not counted.
    coverage: {
      provider: 'v8',
      // Every source file counts, one that no test imports too.
      include: ['src/**/*.{js,jsx}'],
      reporter: [
        ['text', { file: 'coverage.txt', maxCols: 120 }],
        'text-summary',
        'json-summary',
        'html',
      ],
      // The floor, in percent. CI fails below it. Only ever raise it.
      thresholds: {
        lines: 90.5,
        branches: 82.1,
      },
    },
  },
});
