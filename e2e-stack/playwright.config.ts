import { defineConfig, devices } from '@playwright/test'

// The real-stack browser test: a real browser against the production compose stack (Caddy, web client,
// auth, api, worker, Postgres, SeaweedFS as the bucket). Start the stack first (e2e-stack/README.md):
//
//   python3 e2e-stack/stack.py up && npx playwright test -c e2e-stack
//
// The journey is one serial story (first run, upload, view, download, invite, sign in again), so there is
// no parallelism and no retry: a retry would start from a stack that is no longer fresh.

// Chrome, not the Chromium build Playwright ships: the proxy of a video is H.264, which that build cannot play.
// GitHub's Ubuntu runners have Chrome; elsewhere `npx playwright install chrome`. E2E_STACK_CHANNEL=none
// falls back to Chromium (the video step then checks delivery instead of playback).
const channel = process.env.E2E_STACK_CHANNEL ?? 'chrome'

export default defineConfig({
  testDir: './tests',
  outputDir: './test-results',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  timeout: 3 * 60_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI
    ? [['list'], ['html', { open: 'never', outputFolder: 'playwright-report' }]]
    : [['list']],
  use: {
    baseURL: process.env.E2E_STACK_URL ?? 'https://localhost',
    // Caddy's local CA signs the certificate for localhost.
    ignoreHTTPSErrors: true,
    acceptDownloads: true,
    launchOptions: { args: ['--disable-quic'] },
    viewport: { width: 1280, height: 900 },
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'], ...(channel === 'none' ? {} : { channel }) },
    },
  ],
})
