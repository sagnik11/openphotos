// Unit and integration tests of the edge Worker, inside the Workers runtime (Miniflare).
// No containers: the tests hand fake upstreams to handle(). The parity test with Caddy has its own
// config (vitest.parity.config.ts).
import { cloudflareTest } from '@cloudflare/vitest-plugin';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: './test/wrangler.test.jsonc' },
      remoteBindings: false,
    }),
  ],
  test: {
    include: ['test/**/*.test.ts'],
    exclude: ['test/parity/**'],
  },
});
