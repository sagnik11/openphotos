// The Worker under test (test/wrangler.test.jsonc): src/index.ts, plus a Durable Object that runs
// the real ApiContainer proxy code in front of a fake container, so a test can send a download
// through edge -> Durable Object stub -> ServiceContainer.fetch -> container port. And one that runs
// the real WorkerContainer over a fake worker process (test/workerSleep.test.ts).

import { ApiContainer, WorkerContainer, type ServiceContainer } from '../src/containers';
import type { Env } from '../src/env';
import type { Lookup } from '../src/lookout';
import { assertStartable } from './startLimits';

export * from '../src/index';
export { default } from '../src/index';

export const CHUNK = 1024 * 1024;

export interface FakeStats {
  /** Body bytes the fake container has generated so far. */
  produced: number;
  cancelled: boolean;
  completed: boolean;
  starts: number;
  idleTimeouts: number[];
}

/**
 * Answers like the API's ZIP download: ?chunks=N chunks of 1 MiB, generated as they are read. The
 * byte at offset i is floor(i / CHUNK) % 256. ?length=1 sends a Content-Length, ?failAfter=N breaks
 * the stream after N chunks.
 */
export class FakeApiContainer extends ApiContainer {
  private readonly seen: FakeStats = { produced: 0, cancelled: false, completed: false, starts: 0, idleTimeouts: [] };
  private fakeRunning = false;
  private exited = () => {};

  protected override get namespace(): DurableObjectNamespace<ServiceContainer> {
    return (this.env as unknown as { FAKE_API: DurableObjectNamespace<FakeApiContainer> }).FAKE_API;
  }

  /** As if the move had been a while ago. */
  settle(): Promise<void> {
    return settle(this.ctx);
  }

  protected override get container(): Container {
    return {
      running: this.fakeRunning,
      images: { server: 'registry.example/server@sha256:1' },
      start: (options?: ContainerStartupOptions) => {
        assertStartable(options); // as the platform does
        this.fakeRunning = true;
        this.seen.starts += 1;
      },
      inspect: async () => null,
      monitor: () => new Promise<void>((resolve) => (this.exited = resolve)),
      signal: () => {
        this.fakeRunning = false;
        this.exited();
      },
      setInactivityTimeout: async (ms: number) => {
        this.seen.idleTimeouts.push(ms);
      },
      getTcpPort: () => ({ fetch: async (url: string, init?: Request) => this.answer(new URL(url), init) }),
    } as unknown as Container;
  }

  stats(): FakeStats {
    return this.seen;
  }

  private async answer(url: URL, init?: Request): Promise<Response> {
    if (url.pathname === '/api/health') return new Response('ok'); // the readiness check
    if (url.pathname === '/where') return new Response(`${this.ctx.id.name} ${await init?.text()}`);
    const chunks = Number(url.searchParams.get('chunks') ?? 1);
    const failAfter = Number(url.searchParams.get('failAfter') ?? Infinity);
    const seen = this.seen;
    let index = 0;
    let body: ReadableStream<Uint8Array> = new ReadableStream<Uint8Array>(
      {
        pull(controller) {
          if (index >= failAfter) {
            controller.error(new Error('bucket read failed'));
          } else if (index >= chunks) {
            seen.completed = true;
            controller.close();
          } else {
            controller.enqueue(new Uint8Array(CHUNK).fill(index % 256));
            index += 1;
            seen.produced += CHUNK;
          }
        },
        cancel() {
          seen.cancelled = true;
        },
      },
      { highWaterMark: 0 },
    );
    const headers = new Headers({
      'content-type': 'application/zip',
      'content-disposition': 'attachment; filename="Holiday.zip"',
      'cache-control': 'no-store',
    });
    if (url.searchParams.has('length')) {
      const fixed = new FixedLengthStream(chunks * CHUNK);
      void body.pipeTo(fixed.writable).catch(() => {});
      body = fixed.readable;
      headers.set('content-length', String(chunks * CHUNK));
    }
    return new Response(body, { headers });
  }
}

async function settle(ctx: DurableObjectState): Promise<void> {
  const held = await ctx.storage.get<{ place: string }>('holder');
  if (held) await ctx.storage.put('holder', { ...held, since: 0 });
}

/** What the tests set on a FakeWorkerContainer. */
export interface WorkerKnobs {
  /** Another image: a deploy. */
  image: string;
  /** The container starts but its process dies at once (a wrong key, say). */
  dies: boolean;
  /** /healthz answers 503. */
  sick: boolean;
  /** Seconds in /healthz's sleepInSeconds, when no job runs. */
  sleepIn: number;
  /** What /sleep says about the next start. */
  wakeInSeconds: number;
  /** The worker agrees to stop, but its answer never arrives. */
  loseAnswer: boolean;
  /** Milliseconds between agreeing to stop, or the first SIGTERM, and the end of the process. */
  exitTakes: number;
  /** The database does not answer the Worker. */
  blind: boolean;
  /** It cannot be made sure that the container has stopped. */
  stuck: boolean;
  /** Milliseconds between being allowed to start and the start. */
  startTakes: number;
}

/** A worker process and the database, as plain data: they outlive the Durable Object. */
interface World {
  knobs: WorkerKnobs;
  process: { labels: Record<string, string>; stopping: boolean; /** When it ends. */ exitsAt: number } | null;
  queue: string[];
  busy: boolean;
  done: string[];
  starts: number;
  signals: number;
  /** Starts while the worker of another place (`main`, `main-...`) was running. */
  overlaps: number;
  lookups: Lookup[];
}

const worlds = new Map<string, World>();

function worldOf(name: string): World {
  let world = worlds.get(name);
  if (!world) {
    const knobs = {
      image: 'registry.example/server@sha256:1',
      dies: false,
      sick: false,
      sleepIn: 0,
      wakeInSeconds: 3600,
      loseAnswer: false,
      exitTakes: 5,
      blind: false,
      stuck: false,
      startTakes: 0,
    };
    world = { knobs, process: null, queue: [], busy: false, done: [], starts: 0, signals: 0, overlaps: 0, lookups: [] };
    worlds.set(name, world);
  }
  return world;
}

/**
 * WorkerContainer with a fake container that behaves like the real worker process: it works off
 * `queue` when it starts and when it is notified, and decides about sleeping as
 * server/src/openphotos/jobs/runner.py does: a last look at the queue, then it claims nothing more.
 */
export class FakeWorkerContainer extends WorkerContainer {
  private world: World;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, {
      ...env,
      CF_VERSION_METADATA: { id: 'v1', tag: '', timestamp: '' },
      ...(ctx.id.name?.startsWith('always-on') ? { OPENPHOTOS_WORKER_SLEEP: 'off' } : {}),
    });
    this.world = worldOf(ctx.id.name!);
  }

  protected override get namespace(): DurableObjectNamespace<ServiceContainer> {
    return (this.env as unknown as { FAKE_WORKER: DurableObjectNamespace<FakeWorkerContainer> }).FAKE_WORKER;
  }

  override async release(): Promise<void> {
    if (this.world.knobs.stuck) throw new Error('no answer');
    await super.release();
  }

  protected override async beforeStart(): Promise<void> {
    await super.beforeStart();
    const { startTakes } = this.world.knobs;
    if (startTakes) await scheduler.wait(startTakes);
  }

  // --- For the tests ---

  /** As if the move had been a while ago. */
  settle(): Promise<void> {
    return settle(this.ctx);
  }

  /** As after a deploy: the running container is compared with what it should be. */
  recheck(): void {
    this.verified = false;
  }

  /** A new installation. */
  async forget(): Promise<void> {
    worlds.delete(this.ctx.id.name!);
    this.world = worldOf(this.ctx.id.name!);
    await this.ctx.storage.deleteAll();
    await this.ctx.storage.deleteAlarm();
  }

  async stored(): Promise<string[]> {
    return [...(await this.ctx.storage.list()).keys()];
  }

  async wakeOrError(): Promise<string> {
    try {
      await this.wake();
      return 'awake';
    } catch (error) {
      return String(error);
    }
  }

  set(knobs: Partial<WorkerKnobs>): void {
    Object.assign(this.world.knobs, knobs);
  }

  /** A committed job, and the NOTIFY that a running worker hears. */
  commit(job: string): void {
    this.world.queue.push(job);
    this.work();
  }

  /** A handler is running until `busy(false)`. */
  busy(busy: boolean): void {
    this.world.busy = busy;
  }

  crash(): void {
    this.world.process = null;
  }

  /** What a deploy does to the object at any moment: gone from memory, with all it was doing. */
  reset(): void {
    this.ctx.abort('reset by the test');
  }

  async seen() {
    const alarm = await this.ctx.storage.getAlarm();
    const { queue, busy, done, starts, signals, overlaps, lookups } = this.world;
    return { queued: queue, busy, done, starts, signals, overlaps, lookups, running: this.running, alarmIn: alarm === null ? null : alarm - Date.now() };
  }

  /** Moves a time in storage into the past. */
  async age(key: 'lookedAt' | 'startedAt', ms: number): Promise<void> {
    await this.ctx.storage.put(key, Date.now() - ms);
  }

  /** The cron's call; an error comes back as its text (an RPC that rejects is reported as unhandled). */
  async tendOrError(): Promise<string> {
    try {
      return await this.tend();
    } catch (error) {
      return String(error);
    }
  }

  // --- The fake ---

  private get running(): boolean {
    const { world } = this;
    if (world.process && Date.now() >= world.process.exitsAt) world.process = null;
    return world.process !== null;
  }

  private work(): void {
    const { process, knobs, queue, done } = this.world;
    if (!this.running || !process || process.stopping || knobs.dies) return;
    done.push(...queue.splice(0));
  }

  private leave(): void {
    const { process, knobs } = this.world;
    if (!process) return;
    process.stopping = true;
    process.exitsAt = Date.now() + knobs.exitTakes;
  }

  protected override async workIsDue(lookup: Lookup): Promise<boolean> {
    this.world.lookups.push(lookup);
    const due = this.world.queue.length > 0;
    await scheduler.wait(1);
    if (this.world.knobs.blind) throw new Error('connection refused');
    return due;
  }

  protected override get container(): Container {
    const { world } = this;
    const { knobs } = world;
    return {
      running: this.running,
      images: { server: knobs.image },
      start: (options?: ContainerStartupOptions) => {
        if (this.running) throw new Error('the container is already running');
        assertStartable(options); // as the platform does
        const others = [...worlds].filter(([name, other]) => name.startsWith('main') && other !== world).map(([, other]) => other.process);
        if (others.some((other) => other && Date.now() < other.exitsAt)) world.overlaps += 1;
        world.starts += 1;
        world.process = { labels: options?.labels ?? {}, stopping: false, exitsAt: knobs.dies ? Date.now() + 5 : Infinity };
      },
      inspect: async () => (this.running ? { labels: world.process!.labels, image: knobs.image } : null),
      monitor: async () => {
        while (this.running) await scheduler.wait(1);
      },
      signal: () => {
        world.signals += 1;
        // server/src/openphotos/worker.py: a second SIGTERM ends the grace period of running jobs.
        if (world.process?.stopping) world.process = null;
        else this.leave();
      },
      destroy: async () => this.crash(),
      setInactivityTimeout: async () => {},
      getTcpPort: () => ({ fetch: (url: string, init?: RequestInit) => this.answer(new URL(url).pathname, init) }),
    } as unknown as Container;
  }

  private async answer(path: string, init?: RequestInit): Promise<Response> {
    const { world } = this;
    const { knobs } = world;
    await scheduler.wait(1);
    const process = this.running ? world.process : null;
    if (!process || knobs.dies) throw new Error('connection refused');
    if (path === '/healthz') {
      if (!knobs.sick) this.work();
      const ok = !knobs.sick && !process.stopping;
      const body = { phase: process.stopping ? 'stopping' : 'running', sleepInSeconds: world.busy ? null : knobs.sleepIn };
      return Response.json(body, { status: ok ? 200 : 503 });
    }
    if (path !== '/sleep' || init?.method !== 'POST') return new Response(null, { status: 404 });
    if (world.busy || process.stopping) return Response.json({ status: 'busy' }, { status: 409 });
    if (world.queue.length > 0) {
      this.work();
      return Response.json({ status: 'busy' }, { status: 409 });
    }
    this.leave();
    if (knobs.loseAnswer) throw new Error('connection reset');
    return Response.json({
      status: 'asleep',
      wakeInSeconds: knobs.wakeInSeconds,
      stages: ['thumb', 'upload-cleanup'],
      patientStages: ['upload-cleanup'],
      patienceSeconds: 3600,
    });
  }
}
