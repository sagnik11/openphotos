// OpenPhotos on Cloudflare: the edge Worker and the three container classes.
// Design: docs/design/cloudflare-native.md. Guide: docs/deploy-cloudflare.md.

import { handle, type Upstreams } from './edge';
import { missingSettings, type Env } from './env';
import { instanceAt, serverPlace } from './placement';

export { ApiContainer, AuthContainer, WorkerContainer } from './containers';

function containerUpstreams(env: Env, ctx: ExecutionContext): Upstreams {
  const place = serverPlace(env);
  const worker = () => instanceAt(env.WORKER, place);
  return {
    auth: () => instanceAt(env.AUTH, place),
    api: () => instanceAt(env.API, place),
    workerStatus: () => worker().status(),
    // Lost with the request if the browser hangs up first; the cron then finds the job.
    wakeWorker: () => ctx.waitUntil(worker().wake().catch((error: unknown) => console.error('could not wake the worker', error))),
  };
}

/**
 * The Cron Trigger (wrangler.jsonc, `triggers.crons`): starts the worker container if there is work for
 * it, checks its health port, and puts it to sleep when it has been idle (src/containers.ts,
 * WorkerContainer). The worker runs the periodic sweeps itself and says when they need it next
 * (trash purge, the check that the bucket holds a copy of every key, the daily database backup).
 */
export async function tendWorker(env: Pick<Env, 'WORKER'> & Partial<Env>): Promise<boolean> {
  const missing = missingSettings(env as Env, 'worker');
  if (missing.length > 0) {
    console.error(`worker not started: set ${missing.join(', ')} (docs/deploy-cloudflare.md)`);
    return false;
  }
  const state = await instanceAt(env.WORKER, serverPlace(env)).tend();
  if (state === 'down') console.error('worker container is running but /healthz is not OK');
  return state !== 'down';
}

export default {
  fetch(request, env, ctx): Promise<Response> {
    return handle(request, env, containerUpstreams(env, ctx));
  },
  scheduled(_controller, env, ctx): void {
    ctx.waitUntil(tendWorker(env));
  },
} satisfies ExportedHandler<Env>;
