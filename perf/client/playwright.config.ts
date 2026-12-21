import { fileURLToPath } from 'node:url'
import { defineConfig, devices } from '@playwright/test'

// Browser performance tests (OP-033). Chromium only: performance.memory and the long task API are
// Chromium's. Run with `npx playwright test -c perf/client/playwright.config.ts`; results go to
// perf-results/client.json. Not part of `npm run e2e`.
const previewPort = 4180
const devPort = 4181
const root = fileURLToPath(new URL('../..', import.meta.url)) // servers run from the repository root

export default defineConfig({
  testDir: '.',
  testMatch: '*.spec.ts',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 15 * 60_000,
  reporter: [['list']],
  use: {
    ...devices['Desktop Chrome'],
    viewport: { width: 1280, height: 800 },
    launchOptions: { args: ['--enable-precise-memory-info', '--js-flags=--expose-gc'] },
  },
  projects: [
    { name: 'scroll', testMatch: 'scroll.spec.ts', use: { baseURL: `http://127.0.0.1:${previewPort}` } },
    { name: 'hash', testMatch: 'hash.spec.ts', use: { baseURL: `http://127.0.0.1:${devPort}` } },
  ],
  webServer: [
    {
      // The built client, as shipped: run `npm run build` first (CI does).
      command: `npm run preview -- --host 127.0.0.1 --port ${previewPort} --strictPort`,
      url: `http://127.0.0.1:${previewPort}`,
      cwd: root,
      reuseExistingServer: !process.env.CI,
      timeout: 180_000,
    },
    {
      // Source modules for the hashing test (the same code the upload worker runs).
      command: `npx vite --host 127.0.0.1 --port ${devPort} --strictPort`,
      url: `http://127.0.0.1:${devPort}/@vite/client`,
      cwd: root,
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
})
