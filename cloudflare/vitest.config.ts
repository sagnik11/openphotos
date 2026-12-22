// Unit and integration tests of the edge Worker, inside the Workers runtime (Miniflare).
// No containers: the tests hand fake upstreams to handle(), or run a Durable Object over a fake
// container (test/worker.ts). test/lookout.test.ts also wants a Postgres database of its own:
// OPENPHOTOS_TEST_DATABASE_URL (it drops and creates a `jobs` table there). The parity test with Caddy has its own
// config (vitest.parity.config.ts).
import { cloudflareTest } from '@cloudflare/vitest-plugin';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: './test/wrangler.test.jsonc' },
      remoteBindings: false,
      miniflare: {
        bindings: {
          TEST_DATABASE_URL: process.env.OPENPHOTOS_TEST_DATABASE_URL ?? '',
          REQUIRE_DB: process.env.OPENPHOTOS_REQUIRE_DB ?? '',
        },
      },
    }),
  ],
  test: {
    include: ['test/**/*.test.ts'],
    exclude: ['test/parity/**'],
  },
});
