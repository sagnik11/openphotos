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
// Scaling: each class has one named instance for now (placement.ts, instanceAt). The API keeps per-process state (SSE hub, upload rate limits, part-order
// tracking), so spreading requests over several api instances needs sticky routing first, for
// example by user id. More worker instances are safe (the job queue uses SKIP LOCKED): have the
// cron call tend() on "main-2" and so on. Running instances count against the account's
// Containers limits; Durable Object scheduling has no max_instances setting.
//
// Moving (OPENPHOTOS_SERVER_LOCATION): another place means another object, and never may the
// containers of two of them run at the same time. The object of the default place, `main`, keeps
// the record of who holds the service. An object asks it (claim) right before it starts a
// container, and it answers only after the container of the last holder has stopped. Who is refused
// passes the request on to the holder. So switching, there and back, is a change of the setting.

import { DurableObject } from 'cloudflare:workers';
import { apiEnv, authEnv, workerEnv, workerInstance, workerSleeps, WORKER_HEALTH_PORT, type ContainerEnv, type Env } from './env';
import { workIsDue, type Lookup } from './lookout';
import { instanceAt, placeOf, type Place } from './placement';
import { SERVICE_VERSION_HEADER } from './policy';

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

/**
 * After a move the holder keeps the service at least this long. During a deploy the old and the new
 * version of the edge both answer for a moment; without this they would move the service back and
 * forth, a restart each time.
 */
export const SETTLE_MS = 5 * MINUTE;

/** In the storage of the default object, once the service has been moved. */
interface Holder {
  place: Place;
  since: number;
}

/** Another object holds the service: pass the request on. */
class Elsewhere extends Error {
  constructor(readonly place: Place) {
    super(`the service runs in the object for "${place || 'the default place'}"`);
  }
}

/** The object of the same service for another place, over RPC. */
interface Sibling {
  fetch(request: Request): Promise<Response>;
  claim(place: Place): Promise<Place>;
  holder(): Promise<Place>;
  release(): Promise<void>;
}

export abstract class ServiceContainer extends DurableObject<Env> {
  /** A getter (not a field), so the base constructor can read it already. */
  protected abstract get spec(): ServiceSpec;
  /** The objects of this class. */
  protected abstract get namespace(): DurableObjectNamespace<ServiceContainer>;

  /** Which place this object is for (placement.ts). */
  protected readonly place: Place = placeOf(this.ctx.id);
  /** How often this object gave the service up: a start that was allowed before may not go on. */
  private releases = 0;
  /** One change of the holder at a time. */
  private claiming: Promise<unknown> = Promise.resolve();

  /** The port answered since the current container started. */
  private listening = false;
  /** A running container was checked against the wanted image and settings by this instance. */
  protected verified = false;
  private watching = false;
  private starting: Promise<void> | null = null;
  private launching: Promise<void> | null = null;
  private stopping: Promise<void> | null = null;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    // A Durable Object restart (every deploy) forgets the inactivity timeout and the monitor of a
    // container that keeps running: set both again, or Cloudflare stops the container soon.
    if (ctx.container?.running) {
      ctx.blockConcurrencyWhile(async () => {
        // It may be on its way out: a deploy resets the object at any moment, also during a stop.
        await ctx.container!.setInactivityTimeout(this.spec.idleMs).catch((error: unknown) => console.warn('inactivity timeout not set', error));
        this.watch();
      });
    }
  }

  protected get container(): Container {
    const container = this.ctx.container;
    if (!container) throw new Error(`${this.constructor.name} has no container (wrangler.jsonc: containers, exports)`);
    return container;
  }

  protected at(place: Place): Sibling {
    return instanceAt(this.namespace, place) as unknown as Sibling;
  }

  /** Who holds the service. */
  async holder(): Promise<Place> {
    if (this.place !== '') return this.at('').holder();
    return (await this.ctx.storage.get<Holder>('holder'))?.place ?? '';
  }

  /**
   * Asked of the default object by whoever is about to start a container: returns the holder, which
   * is `place` if that may start. By then the container of the last holder has stopped. If that
   * cannot be made sure, this throws and nothing starts.
   */
  claim(place: Place): Promise<Place> {
    const claimed = this.claiming.then(() => this.takeOver(place));
    this.claiming = claimed.catch(() => {});
    return claimed;
  }

  private async takeOver(place: Place): Promise<Place> {
    const held = (await this.ctx.storage.get<Holder>('holder')) ?? { place: '', since: 0 };
    if (held.place === place) return place;
    if (Date.now() - held.since < SETTLE_MS) return held.place;
    console.log(`${this.constructor.name}: moving from ${held.place || 'the default place'} to ${place || 'the default place'}`);
    await (held.place === '' ? this.release() : this.at(held.place).release());
    await this.ctx.storage.put<Holder>('holder', { place, since: Date.now() });
    return place;
  }

  /** Stops the container, and any start that is under way. Returns when it has ended. */
  async release(): Promise<void> {
    this.releases += 1;
    await this.stop();
  }

  /** Whether this object may start a container now; `Elsewhere` if another one holds the service. */
  private async permit(): Promise<() => void> {
    const { releases } = this;
    const holder = await (this.place === '' ? this.claim('') : this.at('').claim(this.place));
    if (holder !== this.place) throw new Elsewhere(holder);
    return () => {
      if (this.releases !== releases) throw new Error('the service was moved while it was starting');
    };
  }

  /** `here`, or `there` in the object that holds the service. */
  protected async whereverItRuns<T>(here: () => Promise<T>, there: (place: Place) => Promise<T>): Promise<T> {
    try {
      return await here();
    } catch (error) {
      if (!(error instanceof Elsewhere)) throw error;
      return there(error.place);
    }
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
    await this.launch();
    if (!this.listening) {
      await this.waitForPort();
      this.listening = true;
    }
    await this.container.setInactivityTimeout(this.spec.idleMs);
  }

  /** The part of a start that does not wait for the service: afterwards the container runs. */
  protected launch(): Promise<void> {
    this.launching ??= this.startContainer().finally(() => {
      this.launching = null;
    });
    return this.launching;
  }

  /** Whether the running container has this deployment's image and settings. */
  protected async runsCurrent(): Promise<boolean> {
    const [options, info] = await Promise.all([this.startOptions(), this.container.inspect()]);
    return info !== null && info.labels[CONFIG_LABEL] === options.labels?.[CONFIG_LABEL];
  }

  /** Called right before a container is started. */
  protected async beforeStart(): Promise<void> {}

  private async startContainer(): Promise<void> {
    const container = this.container;
    const options = await this.startOptions();
    // Containers outlive deploys and secret changes, and get their image and environment only at
    // start. The first call after one compares the running container with what it should be and
    // restarts it if the image or a setting changed.
    if (container.running && !this.verified) {
      if (!(await this.runsCurrent())) {
        console.log(`${this.constructor.name}: image or settings changed; restarting the container`);
        await this.stop();
      }
    }
    this.verified = true;
    if (!container.running) {
      this.listening = false;
      const stillMine = await this.permit();
      await this.beforeStart();
      stillMine();
      container.start(options);
      this.watch();
      // Now already, and again when the port answers: without it the container stops soon after the
      // call that started it has ended, and wake() does not wait for the port.
      await container.setInactivityTimeout(this.spec.idleMs).catch((error: unknown) => console.warn('inactivity timeout not set yet', error));
    }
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

  /**
   * SIGTERM, wait for the exit up to stopGraceMs, then SIGKILL. Without `terminate` the process is
   * already on its way out and is only waited for. Concurrent callers share one stop: a second
   * SIGTERM would take the grace period from the worker's running jobs.
   */
  protected stop({ terminate = true } = {}): Promise<void> {
    this.stopping ??= this.end(terminate).finally(() => {
      this.stopping = null;
    });
    return this.stopping;
  }

  private async end(terminate: boolean): Promise<void> {
    const container = this.container;
    if (!container.running) return;
    const exited = container.monitor().then(
      () => true,
      () => true,
    );
    if (terminate) container.signal(15);
    const graceful = await Promise.race([exited, sleep(this.spec.stopGraceMs).then(() => false)]);
    if (!graceful && container.running) await container.destroy();
    this.listening = false;
  }

  /** Proxies a request from the edge to the service port. Bodies stream in both directions. */
  override async fetch(request: Request): Promise<Response> {
    try {
      await this.ensureRunning();
    } catch (error) {
      if (error instanceof Elsewhere) return this.at(error.place).fetch(request);
      console.error(`${this.constructor.name}: container not available`, error);
      return new Response(null, { status: 503, headers: { 'retry-after': '10' } });
    }
    const url = new URL(request.url);
    url.protocol = 'http:';
    try {
      const response = await this.container.getTcpPort(this.spec.port).fetch(url.href, request);
      return url.pathname === this.spec.readinessPath ? this.withVersion(response) : response;
    } catch (error) {
      console.error(`${this.constructor.name}: request to the container failed`, error);
      this.listening = false;
      return new Response(null, { status: 502 });
    }
  }

  /** Which deployment this object belongs to, and so its container: see ensureRunning. */
  protected get version(): string | undefined {
    return this.env.CF_VERSION_METADATA?.id;
  }

  private withVersion(response: Response): Response {
    if (!this.version) return response;
    const out = new Response(response.body, response);
    out.headers.set(SERVICE_VERSION_HEADER, this.version);
    return out;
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
  protected get namespace(): DurableObjectNamespace<ServiceContainer> {
    return this.env.AUTH;
  }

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
  protected get namespace(): DurableObjectNamespace<ServiceContainer> {
    return this.env.API;
  }

  protected get spec(): ServiceSpec {
    return API_SPEC;
  }
}

/**
 * The job worker (server/, `worker`): thumbnails, RAW, video, the periodic sweeps. 4 vCPUs for
 * three job slots, 12 GiB for decoding (about 3 GiB) with headroom, 20 GB of disk for the scratch
 * directory. OPENPHOTOS_WORKER_INSTANCE picks a smaller type (and fewer slots) for a small library.
 * WorkerContainer decides when it runs.
 */
export const WORKER_SPEC: ServiceSpec = {
  image: 'server',
  instance: workerInstance,
  port: WORKER_HEALTH_PORT,
  readinessPath: '/healthz',
  // The longest allowed. The cron's call every 2 minutes renews it, so it never runs out: the
  // worker is stopped only by agreement (putToSleep), never by this timeout in the middle of a job.
  idleMs: 6 * 60 * MINUTE,
  // Running jobs get OPENPHOTOS_WORKER_GRACE_SECONDS (30) after SIGTERM.
  stopGraceMs: 45_000,
  entrypoint: ['worker'],
  env: workerEnv,
};

/** For /api/health/worker. `lookout`: whether the cron can read the job queue (only when sleeping is on). */
export interface WorkerStatus {
  /** `asleep`: stopped because nothing is due. `down`: it should be running and is not. */
  state: 'running' | 'starting' | 'asleep' | 'down';
  lookout?: 'ok' | 'failing';
  /** The deployment the state is about: `asleep` and `running` are said only of its own image and settings. */
  version?: string;
}

/** Kept in the Durable Object's storage while the worker sleeps by agreement, and only then. */
interface Nap extends Lookup {
  since: number;
  /** Start it by then for the recurring jobs, whatever the queue says. */
  wakeAt: number;
}

type WorkerSibling = Sibling & Pick<WorkerContainer, 'tend' | 'wake' | 'status'>;

/** The worker's /healthz, as far as it matters here. */
interface Pulse {
  ok: boolean;
  /** The process was asked to stop, or agreed to. Running jobs may have their grace period. */
  stopping: boolean;
  /** Seconds until it is worth asking it to sleep; null: a job runs, or it never sleeps. */
  sleepIn: number | null;
}

/** The cron's interval (wrangler.jsonc). */
const TEND_MS = 2 * MINUTE;
/** After a start, look sooner than the cron: a start for housekeeping is over in a minute or so. */
const FIRST_LOOK_MS = 75_000;
/** The cron has not read the queue for this long: nobody knows whether a sleeping worker is needed. */
const LOOKOUT_STALE_MS = 15 * MINUTE;

/**
 * Runs the worker container only while there is work (OPENPHOTOS_WORKER_SLEEP; "off" keeps it up).
 * docs/design/cloudflare-native.md section 4.4 has the whole picture. In short:
 *
 * - wake(): the api queued a job (the edge saw WAKE_HEADER). Starts the container if it is stopped.
 * - tend(): the Cron Trigger. Reads the job queue in Postgres and starts the container if something is
 *   due, if the recurring jobs are, if it stopped without agreement (a crash), or if the image or the
 *   settings are new. So every deploy proves that the worker still starts.
 * - putToSleep(): once the worker says it has been idle long enough, asks it to stop. The worker
 *   decides with a last look at the queue and claims nothing afterwards. A job committed before
 *   that look keeps it up. One committed later comes with a wake() that is later still, and wake()
 *   waits for the stop to finish and starts the container again.
 *
 * Every deploy and every change of a secret resets this object at once, at any point of all this, while
 * the container goes on. So nothing depends on what is only in memory: the container says itself
 * whether it is stopping (awake()), a stop or start that was cut off leaves no nap behind, which
 * makes the next look start the worker, and the alarm is set before every start.
 */
export class WorkerContainer extends ServiceContainer {
  private fallingAsleep: Promise<void> | null = null;

  protected get namespace(): DurableObjectNamespace<ServiceContainer> {
    return this.env.WORKER;
  }

  protected override at(place: Place): WorkerSibling {
    return super.at(place) as WorkerSibling;
  }

  /** Another place takes over: it starts its own worker, so this one has nothing to come back for. */
  override async release(): Promise<void> {
    await super.release();
    await this.ctx.storage.delete('nap');
    await this.ctx.storage.deleteAlarm();
  }

  protected get spec(): ServiceSpec {
    return WORKER_SPEC;
  }

  /** Nothing of the worker is served to the public. */
  override async fetch(): Promise<Response> {
    return new Response(null, { status: 404 });
  }

  /** The Cron Trigger. Returns the state it leaves the worker in. */
  tend(): Promise<WorkerStatus['state']> {
    return this.whereverItRuns(
      () => this.tendThis(),
      (place) => this.at(place).tend(),
    );
  }

  private async tendThis(): Promise<WorkerStatus['state']> {
    await this.awake();
    if (workerSleeps(this.env)) {
      const nap = await this.nap();
      const due = await this.look(nap);
      const rested = nap !== undefined && !due && Date.now() < nap.wakeAt && (await this.proven());
      // Checked last: a wake() may have started the container during the look.
      if (rested && !this.container.running) return 'asleep';
      await this.awake();
    }
    await this.ensureRunning();
    const pulse = await this.pulse();
    if (pulse.ok) await this.considerSleep(pulse);
    // Stopped without a nap: it crashed, or its agreement got lost. The next look starts it.
    if (!this.container.running) return (await this.nap()) ? 'asleep' : 'down';
    return pulse.ok ? 'running' : 'down';
  }

  /** Starts the worker if it sleeps or is stopping. Returns once it is starting, not when it is up. */
  async wake(): Promise<void> {
    await this.awake();
    if (this.container.running) return; // the database notifies it
    let moved = false;
    await this.whereverItRuns(
      () => this.launch(),
      (place) => {
        moved = true;
        return this.at(place).wake();
      },
    );
    if (moved) return;
    // The rest of the start outlives this call (and the request behind it); the cron and the alarm
    // take over if it does not.
    this.ctx.waitUntil(this.ensureRunning().catch((error: unknown) => console.error('worker start failed', error)));
  }

  /** Between two cron runs: soon after a start, and when the worker expects to have been idle for long enough. */
  override async alarm(): Promise<void> {
    if (!workerSleeps(this.env)) return;
    await this.tend().catch((error: unknown) => console.error('worker not tended', error));
  }

  /** For /api/health/worker. Public, so it never starts the worker or asks the database. */
  async status(): Promise<WorkerStatus> {
    if (!this.container.running) {
      const holder = await this.holder();
      if (holder !== this.place) return this.at(holder).status();
    }
    const sleeps = workerSleeps(this.env);
    const lookedAt = (await this.ctx.storage.get<number>('lookedAt')) ?? 0;
    const lookout = Date.now() - lookedAt < LOOKOUT_STALE_MS ? 'ok' : 'failing';
    return { state: await this.state(sleeps, lookout), ...(sleeps ? { lookout } : {}), ...(this.version ? { version: this.version } : {}) };
  }

  private async state(sleeps: boolean, lookout: WorkerStatus['lookout']): Promise<WorkerStatus['state']> {
    const nap = sleeps ? await this.nap() : undefined;
    if (nap) {
      // Asleep is healthy only while somebody watches over it: the cron reads the queue, and
      // started it in time for the recurring jobs.
      const watched = lookout === 'ok' && Date.now() < nap.wakeAt + LOOKOUT_STALE_MS;
      return watched && (await this.proven()) ? 'asleep' : 'down';
    }
    // An old container after a deploy proves nothing about the new image and settings.
    if (!this.container.running || !(await this.runsCurrent())) return 'down';
    const { ok } = await this.pulse();
    if (ok) return 'running';
    if (!(await this.proven())) return 'down';
    const startedAt = (await this.ctx.storage.get<number>('startedAt')) ?? 0;
    return Date.now() - startedAt < START_TIMEOUT_MS ? 'starting' : 'down';
  }

  /** Waits until a stop that is under way is over, also one that this object began before it was reset. */
  private async awake(): Promise<void> {
    if (!this.fallingAsleep && !this.verified && this.container.running) {
      // Only until the container has been compared after a reset. No second SIGTERM: it would take
      // the grace period from running jobs.
      const { stopping } = await this.pulse();
      if (stopping) this.fallAsleep(() => this.stop({ terminate: false }));
    }
    while (this.fallingAsleep) await this.fallingAsleep.catch(() => {});
  }

  /** One stop at a time; awake() waits for it. */
  private fallAsleep(stop: () => Promise<void>): Promise<void> {
    this.fallingAsleep ??= stop().finally(() => {
      this.fallingAsleep = null;
    });
    return this.fallingAsleep;
  }

  private nap(): Promise<Nap | undefined> {
    return this.ctx.storage.get<Nap>('nap');
  }

  protected override async beforeStart(): Promise<void> {
    // From here on "not running" means it failed, not that it sleeps.
    await this.ctx.storage.delete('nap');
    await this.ctx.storage.put('startedAt', Date.now());
    if (workerSleeps(this.env)) await this.ctx.storage.setAlarm(Date.now() + FIRST_LOOK_MS);
  }

  /** Whether a job is due. When the database does not answer, nap.wakeAt still starts the worker. */
  private async look(nap: Nap | undefined): Promise<boolean> {
    try {
      const due = await this.workIsDue(nap ?? {});
      await this.ctx.storage.put('lookedAt', Date.now());
      return due;
    } catch (error) {
      console.error('could not read the job queue from the Worker; the worker container still wakes for new uploads and on schedule', error);
      return false;
    }
  }

  /** Replaced in the tests. */
  protected workIsDue(lookup: Lookup): Promise<boolean> {
    return workIsDue(this.env.OPENPHOTOS_DATABASE_URL ?? '', lookup);
  }

  /** Whether a worker with this deployment's image and settings has been up and healthy. */
  private async proven(): Promise<boolean> {
    const { labels } = await this.startOptions();
    return (await this.ctx.storage.get<string>('proven')) === labels?.[CONFIG_LABEL];
  }

  private async recordProof(): Promise<void> {
    const { labels } = await this.startOptions();
    await this.ctx.storage.put('proven', labels?.[CONFIG_LABEL]);
  }

  private async pulse(): Promise<Pulse> {
    try {
      const response = await this.container
        .getTcpPort(this.spec.port)
        .fetch('http://worker/healthz', { signal: AbortSignal.timeout(5_000) });
      const body = await response.json<{ phase?: string; sleepInSeconds?: number | null }>();
      // Remember that it works, unless it is a worker from before the last deploy.
      if (response.ok && !(await this.proven()) && (await this.runsCurrent())) await this.recordProof();
      return { ok: response.ok, stopping: body.phase === 'stopping', sleepIn: body.sleepInSeconds ?? null };
    } catch {
      return { ok: false, stopping: false, sleepIn: null };
    }
  }

  private async considerSleep({ sleepIn }: Pulse): Promise<void> {
    if (sleepIn === null || !workerSleeps(this.env)) return;
    if (sleepIn > 0) {
      // Sooner than the next cron run: come back for it.
      if (sleepIn * 1000 < TEND_MS) await this.ctx.storage.setAlarm(Date.now() + sleepIn * 1000 + 1_000);
      return;
    }
    await this.fallAsleep(() => this.putToSleep());
  }

  private async putToSleep(): Promise<void> {
    let response: Response;
    let answer: { wakeInSeconds: number } & Lookup;
    try {
      response = await this.container
        .getTcpPort(this.spec.port)
        .fetch('http://worker/sleep', { method: 'POST', signal: AbortSignal.timeout(20_000) });
      if (response.status !== 200) {
        await response.body?.cancel();
        return; // something came up
      }
      answer = await response.json();
    } catch (error) {
      // No answer: it may have agreed all the same. If so, see it out; the cron then starts it again,
      // because nothing says that it may sleep.
      console.error('the worker did not say whether it goes to sleep', error);
      const { ok, stopping } = await this.pulse();
      if (!ok) await this.stop({ terminate: !stopping });
      return;
    }
    const { wakeInSeconds, stages, patientStages, patienceSeconds } = answer;
    const now = Date.now();
    const nap: Nap = { since: now, wakeAt: now + wakeInSeconds * 1000, stages, patientStages, patienceSeconds };
    await this.ctx.storage.put('nap', nap);
    await this.stop({ terminate: false });
    // For the cost section of docs/deploy-cloudflare.md: the sum of these is what is billed.
    const ran = (Date.now() - ((await this.ctx.storage.get<number>('startedAt')) ?? now)) / MINUTE;
    console.log(`worker asleep after ${ran.toFixed(1)} minutes, nothing to do; next start by ${new Date(nap.wakeAt).toISOString()}`);
  }
}
