// Header parity with Caddy: test/parity/parity.test.ts. Needs the recording of the real proxy,
// made by scripts/collect-headers.mjs (see .github/workflows/cloudflare-worker.yml for the steps).
import { readFileSync } from 'node:fs';
import { cloudflareTest } from '@cloudflare/vitest-plugin';
import { defineConfig } from 'vitest/config';

const recording = process.env.CADDY_HEADERS_FILE;
if (!recording) {
  throw new Error('set CADDY_HEADERS_FILE to the output of scripts/collect-headers.mjs (run against the Caddy proxy)');
}

export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: './test/parity/wrangler.parity.jsonc' },
      remoteBindings: false,
      miniflare: { bindings: { CADDY_HEADERS: readFileSync(recording, 'utf8') } },
    }),
  ],
  test: {
    include: ['test/parity/**/*.test.ts'],
  },
});
