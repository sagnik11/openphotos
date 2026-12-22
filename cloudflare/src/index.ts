// OpenPhotos on Cloudflare: the edge Worker and the three container classes.
// Design: docs/design/cloudflare-native.md. Guide: docs/deploy-cloudflare.md.

import { INSTANCE } from './containers';
import { handle, type Upstreams } from './edge';
import { missingSettings, type Env } from './env';

export { ApiContainer, AuthContainer, WorkerContainer } from './containers';

function containerUpstreams(env: Env): Upstreams {
  return {
    auth: () => env.AUTH.getByName(INSTANCE),
    api: () => env.API.getByName(INSTANCE),
    workerHealthy: () => env.WORKER.getByName(INSTANCE).healthy(),
  };
}

/**
 * The Cron Trigger (wrangler.jsonc, `triggers.crons`): starts the worker container if it is not
 * running and checks its health port. The worker runs the periodic sweeps itself (lease reclaim,
 * trash purge, the check that the bucket holds a copy of every key), so keeping it up keeps them
 * running. It does not back up the database yet.
 */
export async function keepWorkerAlive(env: Pick<Env, 'WORKER'> & Partial<Env>): Promise<boolean> {
  const missing = missingSettings(env as Env, 'worker');
  if (missing.length > 0) {
    console.error(`worker not started: set ${missing.join(', ')} (docs/deploy-cloudflare.md)`);
    return false;
  }
  const healthy = await env.WORKER.getByName(INSTANCE).keepAlive();
  if (!healthy) console.error('worker container is running but /healthz is not OK');
  return healthy;
}

export default {
  fetch(request, env): Promise<Response> {
    return handle(request, env, containerUpstreams(env));
  },
  scheduled(_controller, env, ctx): void {
    ctx.waitUntil(keepWorkerAlive(env));
  },
} satisfies ExportedHandler<Env>;
