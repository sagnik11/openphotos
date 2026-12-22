// The three containers, one Durable Object class each, running the same images as compose.yml:
// auth/Dockerfile for auth, server/Dockerfile for api and worker.
//
// They use Durable Object scheduling (wrangler.jsonc: `scheduling_policy: "durable_object"`), the
// current Containers model: each Durable Object starts its own container with
// `ctx.container.start({ image, instance, env, ... })`, so image, instance type and environment
// are chosen here, in code. (@cloudflare/containers' Container class only supports the legacy
// scheduling policy, so this file does the little it did for us: wait for the port, proxy
// requests, keep the container up for a while, restart it when the image or settings change.)
//
// Scaling: each class has one named instance for now (INSTANCE; the edge and the cron address it
// with getByName). The API keeps per-process state (SSE hub, upload rate limits, part-order
// tracking), so spreading requests over several api instances needs sticky routing first, for
// example by user id. More worker instances are safe (the job queue uses SKIP LOCKED): have the
// cron call keepAlive on "main-2" and so on. Running instances count against the account's
// Containers limits; Durable Object scheduling has no max_instances setting.

import { DurableObject } from 'cloudflare:workers';
import { apiEnv, authEnv, workerEnv, workerInstance, WORKER_HEALTH_PORT, type ContainerEnv, type Env } from './env';

export const INSTANCE = 'main';

type InstanceType = 'basic' | 'standard-1' | 'standard-2' | 'standard-3' | 'standard-4';

export interface ServiceSpec {
  /** Key of the image in wrangler.jsonc (`containers[].images`), resolved by Wrangler at deploy. */
  image: string;
  /**
   * vCPU / memory / disk: basic 1/4 / 1 GiB / 4 GB, standard-2 1 / 6 GiB / 12 GB,
   * standard-4 4 / 12 GiB / 20 GB (the others: env.ts, WORKER_INSTANCES). Billed per 10 ms
   * while running. A function of the settings, so the owner can size the worker.
   */
  instance(env: Env): InstanceType;
  port: number;
  /** Polled until the service answers at all (any status: the API answers 503 in key-error mode). */
  readinessPath: string;
  /** How long the container keeps running after the last request (at most 6 hours). */
  idleMs: number;
  /** SIGTERM, then this long before SIGKILL when the container is restarted. */
  stopGraceMs: number;
  entrypoint?: string[];
  env(env: Env): ContainerEnv;
}

/** A cold start may pull the image first, and the API imports libvips: be patient. */
const START_TIMEOUT_MS = 180_000;
const POLL_MS = 500;
/** Cloudflare allows label names of 1 to 16 bytes; start() throws for a longer one. */
const CONFIG_LABEL = 'op-config';

const MINUTE = 60_000;
const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * What a container was started with, as a short digest stored in its labels. `restart` is
 * OPENPHOTOS_RESTART: a new value changes the digest and so restarts the container.
 */
export async function configFingerprint(options: ContainerStartupOptions, restart = ''): Promise<string> {
  const { labels: _labels, ...rest } = options;
  const env = Object.entries(rest.env ?? {}).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  const data = new TextEncoder().encode(JSON.stringify({ ...rest, env, restart }));
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', data));
  return Array.from(digest.subarray(0, 16), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

/** Everything a container is started with. Its limits are checked in test/startLimits.ts. */
export async function buildStartOptions(spec: ServiceSpec, image: string, env: Env): Promise<ContainerStartupOptions> {
  const options: ContainerStartupOptions = {
    image,
    instance: spec.instance(env),
    env: spec.env(env),
    // Direct outbound connections: PostgreSQL on TCP 5432 to PlanetScale (LISTEN/NOTIFY needs a
    // real session, so no Hyperdrive), HTTPS to the bucket, SMTP.
    enableInternet: true,
    ...(spec.entrypoint ? { entrypoint: spec.entrypoint } : {}),
  };
  const fingerprint = await configFingerprint(options, env.OPENPHOTOS_RESTART?.trim() ?? '');
  return { ...options, labels: { [CONFIG_LABEL]: fingerprint } };
}

export abstract class ServiceContainer extends DurableObject<Env> {
  /** A getter (not a field), so the base constructor can read it already. */
  protected abstract get spec(): ServiceSpec;

  /** The port answered since the current container started. */
  private listening = false;
  /** A running container was checked against the wanted image and settings by this instance. */
  private verified = false;
  private watching = false;
  private starting: Promise<void> | null = null;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    // A Durable Object restart (every deploy) forgets the inactivity timeout and the monitor of a
    // container that keeps running: set both again, or Cloudflare stops the container soon.
    if (ctx.container?.running) {
      ctx.blockConcurrencyWhile(async () => {
        await ctx.container!.setInactivityTimeout(this.spec.idleMs);
        this.watch();
      });
    }
  }

  protected get container(): Container {
    const container = this.ctx.container;
    if (!container) throw new Error(`${this.constructor.name} has no container (wrangler.jsonc: containers, exports)`);
    return container;
  }

  /** The start options for the current deployment's image and settings. */
  protected async startOptions(): Promise<ContainerStartupOptions> {
    const image = this.container.images[this.spec.image];
    if (!image) throw new Error(`image "${this.spec.image}" is not in this deployment (wrangler.jsonc)`);
    return buildStartOptions(this.spec, image, this.env);
  }

  /** Starts the container if needed and waits until its port answers. Concurrent callers share it. */
  protected ensureRunning(): Promise<void> {
    if (this.container.running && this.listening && this.verified) return Promise.resolve();
    this.starting ??= this.startIfNeeded().finally(() => {
      this.starting = null;
    });
    return this.starting;
  }

  private async startIfNeeded(): Promise<void> {
    const container = this.container;
    const options = await this.startOptions();
    // Containers outlive deploys and secret changes, and get their image and environment only at
    // start. The first call after one compares the running container with what it should be and
    // restarts it if the image or a setting changed.
    if (container.running && !this.verified) {
      const info = await container.inspect();
      if (info && info.labels[CONFIG_LABEL] !== options.labels?.[CONFIG_LABEL]) {
        console.log(`${this.constructor.name}: image or settings changed; restarting the container`);
        await this.stop();
      }
    }
    this.verified = true;
    if (!container.running) {
      this.listening = false;
      container.start(options);
      this.watch();
    }
    if (!this.listening) {
      await this.waitForPort();
      this.listening = true;
    }
    await container.setInactivityTimeout(this.spec.idleMs);
  }

  private async waitForPort(): Promise<void> {
    const port = this.container.getTcpPort(this.spec.port);
    const deadline = Date.now() + START_TIMEOUT_MS;
    let lastError: unknown;
    while (Date.now() < deadline) {
      if (!this.container.running) throw new Error(`${this.constructor.name}: container exited while starting`);
      try {
        const response = await port.fetch(`http://container${this.spec.readinessPath}`, { signal: AbortSignal.timeout(5_000) });
        await response.body?.cancel();
        return;
      } catch (error) {
        lastError = error;
      }
      await sleep(POLL_MS);
    }
    throw new Error(`${this.constructor.name}: port ${this.spec.port} not answering after ${START_TIMEOUT_MS} ms: ${String(lastError)}`);
  }

  /** Logs the container's exit, and forgets that it was listening. */
  private watch(): void {
    if (this.watching) return;
    this.watching = true;
    this.container
      .monitor()
      .then(
        () => console.log(`${this.constructor.name}: container exited`),
        (error: unknown) => console.error(`${this.constructor.name}: container stopped`, error),
      )
      .finally(() => {
        this.watching = false;
        this.listening = false;
      });
  }

  /** SIGTERM, wait for the exit up to stopGraceMs, then SIGKILL. */
  protected async stop(): Promise<void> {
    const container = this.container;
    if (!container.running) return;
    const exited = container.monitor().then(
      () => true,
      () => true,
    );
    container.signal(15);
    const graceful = await Promise.race([exited, sleep(this.spec.stopGraceMs).then(() => false)]);
    if (!graceful && container.running) await container.destroy();
    this.listening = false;
  }

  /** Proxies a request from the edge to the service port. Bodies stream in both directions. */
  override async fetch(request: Request): Promise<Response> {
    try {
      await this.ensureRunning();
    } catch (error) {
      console.error(`${this.constructor.name}: container not available`, error);
      return new Response(null, { status: 503, headers: { 'retry-after': '10' } });
    }
    const url = new URL(request.url);
    url.protocol = 'http:';
    try {
      return await this.container.getTcpPort(this.spec.port).fetch(url.href, request);
    } catch (error) {
      console.error(`${this.constructor.name}: request to the container failed`, error);
      this.listening = false;
      return new Response(null, { status: 502 });
    }
  }
}

/** Better Auth (auth/): Node, mostly idle; argon2 on sign-in fits in 1 GiB. */
export const AUTH_SPEC: ServiceSpec = {
  image: 'auth',
  instance: () => 'basic',
  port: 8081,
  readinessPath: '/api/auth/health',
  // Stays up through a browsing session; a cold start costs the next sign-in a few seconds.
  idleMs: 45 * MINUTE,
  stopGraceMs: 15_000,
  env: authEnv,
};

export class AuthContainer extends ServiceContainer {
  protected get spec(): ServiceSpec {
    return AUTH_SPEC;
  }
}

/** The FastAPI server (server/, CMD ["api"]): decrypts and streams media, ZIPs, map tiles. */
export const API_SPEC: ServiceSpec = {
  image: 'server',
  instance: () => 'standard-2',
  port: 8080,
  readinessPath: '/api/health',
  // Long, so the library opens without a cold start through an evening of use. Cloudflare counts
  // this from when the Durable Object becomes inactive, and an object with a request or response
  // stream in flight is active: uploads, SSE streams and ZIP downloads hold the container up, so
  // nothing renews the timeout per request (docs/deploy-cloudflare.md section 19, long downloads).
  idleMs: 45 * MINUTE,
  stopGraceMs: 15_000,
  env: apiEnv,
};

export class ApiContainer extends ServiceContainer {
  protected get spec(): ServiceSpec {
    return API_SPEC;
  }
}

/**
 * The job worker (server/, `worker`): thumbnails, RAW, video, the periodic sweeps. 4 vCPUs for
 * three job slots, 12 GiB for decoding (about 3 GiB) with headroom, 20 GB of disk for the scratch
 * directory. OPENPHOTOS_WORKER_INSTANCE picks a smaller type (and fewer slots) for a small library.
 * It never sleeps: the Cron Trigger calls keepAlive every 2 minutes, which also starts it again
 * after it stopped.
 */
export const WORKER_SPEC: ServiceSpec = {
  image: 'server',
  instance: workerInstance,
  port: WORKER_HEALTH_PORT,
  readinessPath: '/healthz',
  // The longest allowed. The cron's call every 2 minutes renews it, so it never runs out.
  idleMs: 6 * 60 * MINUTE,
  // Running jobs get OPENPHOTOS_WORKER_GRACE_SECONDS (30) after SIGTERM.
  stopGraceMs: 45_000,
  entrypoint: ['worker'],
  env: workerEnv,
};

export class WorkerContainer extends ServiceContainer {
  protected get spec(): ServiceSpec {
    return WORKER_SPEC;
  }

  /** Nothing of the worker is served to the public. */
  override async fetch(): Promise<Response> {
    return new Response(null, { status: 404 });
  }

  /** The Cron Trigger: start the worker if it is not running, then check /healthz. */
  async keepAlive(): Promise<boolean> {
    await this.ensureRunning();
    return this.probe();
  }

  /** For /api/health/worker: whether the worker runs and /healthz is OK. Never starts it. */
  async healthy(): Promise<boolean> {
    if (!this.container.running) return false;
    return this.probe();
  }

  private async probe(): Promise<boolean> {
    try {
      const response = await this.container
        .getTcpPort(this.spec.port)
        .fetch('http://worker/healthz', { signal: AbortSignal.timeout(5_000) });
      await response.body?.cancel();
      return response.ok;
    } catch {
      return false;
    }
  }
}
