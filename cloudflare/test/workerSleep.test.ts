// When the worker container runs: the real WorkerContainer in its Durable Object, over a fake
// container (test/worker.ts) that behaves like the worker process. The process's own half, the
// decision to stop, is tested against Postgres in server/tests/jobs/test_sleep.py.
import { runDurableObjectAlarm } from 'cloudflare:test';
import { describe, expect, it, vi } from 'vitest';
import { testEnv } from './helpers';
import type { FakeWorkerContainer, WorkerKnobs } from './worker';

const namespace = (testEnv as unknown as { FAKE_WORKER: DurableObjectNamespace<FakeWorkerContainer> }).FAKE_WORKER;
type WorkerStub = DurableObjectStub<FakeWorkerContainer>;
const MINUTE = 60_000;
let count = 0;

/** A worker that has been up once with this deployment's image and settings, and now sleeps. */
async function sleeping(knobs: Partial<WorkerKnobs> = {}): Promise<WorkerStub> {
  const worker = namespace.getByName(`w${count++}`);
  await worker.set(knobs);
  expect(await worker.tend()).toBe('asleep');
  expect(await worker.seen()).toMatchObject({ starts: 1, running: false });
  return worker;
}

/** The api commits a job, and its response reaches the edge. */
async function upload(worker: WorkerStub, job: string): Promise<void> {
  await worker.commit(job);
  await worker.wake();
}

async function finished(worker: WorkerStub, jobs: string[]): Promise<void> {
  for (let i = 0; i < 200; i++) {
    const { done } = await worker.seen();
    if (jobs.every((job) => done.includes(job))) return;
    await scheduler.wait(10);
  }
  throw new Error(`not done in time: ${jobs.join(', ')}`);
}

describe('starting', () => {
  it('starts for a queued job at once, without the cron', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'photo');
    expect(await worker.seen()).toMatchObject({ starts: 2, running: true });
    await finished(worker, ['photo']);
  });

  it('starts one container for many wake-ups at once, also with the cron among them', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 600 });
    await Promise.all([upload(worker, 'a'), upload(worker, 'b'), worker.tend(), upload(worker, 'c')]);
    await finished(worker, ['a', 'b', 'c']);
    const { starts, done } = await worker.seen();
    expect(starts).toBe(2);
    expect([...done].sort()).toEqual(['a', 'b', 'c']);
  });

  it('finds a job whose wake-up got lost, or a retry that fell due, at the next cron run', async () => {
    const worker = await sleeping();
    await worker.commit('retry');
    expect(await worker.tend()).toBe('asleep'); // started, did it, and stopped again
    expect(await worker.seen()).toMatchObject({ starts: 2, done: ['retry'] });
  });

  it('looks without starting anything, only for what this worker does, and lets housekeeping wait', async () => {
    const worker = await sleeping();
    expect(await worker.tend()).toBe('asleep');
    const { lookups, starts } = await worker.seen();
    expect(starts).toBe(1);
    expect(lookups.at(-1)).toMatchObject({
      stages: ['thumb', 'upload-cleanup'],
      patientStages: ['upload-cleanup'],
      patienceSeconds: 3600,
    });
  });

  it('starts for the recurring jobs when the worker said so, even if the queue cannot be read', async () => {
    const worker = await sleeping({ wakeInSeconds: 0.05, blind: true });
    await scheduler.wait(60);
    await worker.set({ wakeInSeconds: 3600 });
    await worker.tend();
    expect((await worker.seen()).starts).toBe(2);
    await worker.tend();
    expect((await worker.seen()).starts).toBe(2);
  });

  it('starts again after a crash, also when no job is due yet', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'photo');
    await finished(worker, ['photo']);
    await worker.crash(); // in the middle of a job, say: its lease has not run out
    expect(await worker.status()).toMatchObject({ state: 'down' });
    expect(await worker.tend()).toBe('running');
    expect((await worker.seen()).starts).toBe(3);
  });
});

describe('stopping', () => {
  it('leaves the worker up while a job runs and until it has been idle long enough', async () => {
    const worker = await sleeping();
    await worker.busy(true);
    await upload(worker, 'photo');
    expect(await worker.tend()).toBe('running');
    await worker.set({ sleepIn: 300 });
    await worker.busy(false);
    expect(await worker.tend()).toBe('running');
    await worker.set({ sleepIn: 0 });
    expect(await worker.tend()).toBe('asleep');
    // It ended by itself: no signal that could cut a job short.
    expect(await worker.seen()).toMatchObject({ starts: 2, signals: 0, running: false });
  });

  it('comes back between two cron runs when the time is nearly up', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 40 });
    await upload(worker, 'photo');
    expect((await worker.seen()).alarmIn).toBeGreaterThan(60_000); // the first look after a start
    await worker.tend();
    const { alarmIn } = await worker.seen();
    expect(alarmIn).toBeGreaterThan(35_000);
    expect(alarmIn).toBeLessThan(45_000);
    await worker.set({ sleepIn: 0 });
    expect(await runDurableObjectAlarm(worker)).toBe(true);
    expect(await worker.seen()).toMatchObject({ running: false, starts: 2 });
  });

  it('starts again for a job that arrives while the worker is stopping', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'first');
    await finished(worker, ['first']);
    await worker.set({ sleepIn: 0, exitTakes: 150 });
    const stopping = worker.tend();
    await scheduler.wait(60); // it has agreed and is on its way out
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'second');
    await stopping;
    await finished(worker, ['first', 'second']);
    expect(await worker.seen()).toMatchObject({ starts: 3, done: ['first', 'second'], running: true });
  });

  it('loses no job and runs none twice, whenever it arrives', { timeout: 30_000 }, async () => {
    const worker = await sleeping({ exitTakes: 4 });
    const jobs: string[] = [];
    for (let i = 0; i < 60; i++) {
      const stopping = worker.tend();
      await scheduler.wait(i % 12);
      jobs.push(`job${i}`);
      await upload(worker, `job${i}`);
      await stopping;
      await finished(worker, jobs);
    }
    expect((await worker.seen()).done).toEqual(jobs);
  });

  it('starts again when the answer got lost, since nothing says that it may sleep', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'photo');
    await finished(worker, ['photo']);
    await worker.set({ sleepIn: 0, loseAnswer: true });
    expect(await worker.tend()).toBe('down');
    expect((await worker.seen()).running).toBe(false);
    expect((await worker.status()).state).toBe('down');
    await worker.set({ loseAnswer: false, sleepIn: 600 });
    expect(await worker.tend()).toBe('running');
  });
});

describe('a deploy resets the Durable Object at any moment', () => {
  /** Resets the object while `during` runs in it. Returns a stub of the new one. */
  async function resetDuring(worker: WorkerStub, name: string, during: Promise<unknown>, after: number): Promise<WorkerStub> {
    const settled = during.catch(() => {});
    await scheduler.wait(after);
    await Promise.resolve(worker.reset()).catch(() => {});
    await settled;
    return namespace.getByName(name);
  }

  it('loses no job, whether it was deciding, stopping or starting', { timeout: 60_000 }, async () => {
    for (let after = 0; after < 24; after++) {
      const name = `reset${after}`;
      const old = namespace.getByName(name);
      await old.set({ exitTakes: 8 });
      expect(await old.tend()).toBe('asleep');
      // First half: during the cron's run (start, look, stop). Second half: during a wake-up.
      const wakes = after >= 12;
      await old.commit('before');
      const worker = await resetDuring(old, name, wakes ? old.wake() : old.tend(), after % 12);
      await upload(worker, 'after');
      await worker.tend(); // the next cron run
      await finished(worker, ['before', 'after']);
      const { done, signals } = await worker.seen();
      expect([...done].sort()).toEqual(['after', 'before']);
      expect(signals).toBe(0);
    }
  });

  it('starts the worker again for a job that finds it on its way out', async () => {
    const name = 'reset-leaving';
    const old = namespace.getByName(name);
    await old.set({ exitTakes: 300 });
    const tended = old.tend();
    await vi.waitFor(async () => expect(await old.stored()).toContain('nap'), { interval: 5 }); // it has agreed to stop
    const worker = await resetDuring(old, name, tended, 0);
    expect(await worker.seen()).toMatchObject({ starts: 1, running: true });
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'photo'); // no cron needed
    expect(await worker.seen()).toMatchObject({ starts: 2, signals: 0 });
    await finished(worker, ['photo']);
  });

  it('gives a running job its whole grace period, also when the reset comes in the middle of it', async () => {
    const name = 'reset-grace';
    let worker = namespace.getByName(name);
    await worker.set({ sleepIn: 600, exitTakes: 200 });
    await worker.tend();
    await worker.busy(true);
    // The deploy: a new image, and a new object that stops the old container.
    await worker.set({ image: 'registry.example/server@sha256:2' });
    worker = await resetDuring(worker, name, Promise.resolve(), 0);
    expect((await worker.status()).state).toBe('down'); // the old worker still runs
    worker = await resetDuring(worker, name, worker.tend(), 60); // a second deploy, or a changed secret
    expect(await worker.seen()).toMatchObject({ starts: 1, signals: 1, running: true });
    await worker.busy(false);
    expect(await worker.tend()).toBe('running');
    // A second SIGTERM would have cut the job short.
    expect(await worker.seen()).toMatchObject({ starts: 2, signals: 1 });
    expect(await worker.status()).toEqual({ state: 'running', lookout: 'ok', version: 'v1' });
  });
});

describe('the state behind /api/health/worker', () => {
  it('tells asleep from running, and asks nobody', async () => {
    const worker = await sleeping();
    const before = await worker.seen();
    expect(await worker.status()).toEqual({ state: 'asleep', lookout: 'ok', version: 'v1' });
    const after = await worker.seen();
    expect([after.starts, after.lookups.length]).toEqual([before.starts, before.lookups.length]);
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'photo');
    expect(await worker.status()).toEqual({ state: 'running', lookout: 'ok', version: 'v1' });
  });

  it('is starting for a while, then down, when the worker does not get healthy', async () => {
    const worker = await sleeping();
    await worker.set({ sick: true });
    await worker.commit('photo');
    void worker.wake();
    await scheduler.wait(20);
    expect((await worker.status()).state).toBe('starting');
    await worker.age('startedAt', 10 * MINUTE);
    expect((await worker.status()).state).toBe('down');
  });

  it('is down when nobody has read the queue for a while', async () => {
    const worker = await sleeping();
    await worker.set({ blind: true });
    await worker.age('lookedAt', 16 * MINUTE);
    await worker.tend();
    expect(await worker.status()).toEqual({ state: 'down', lookout: 'failing', version: 'v1' });
    await worker.set({ blind: false });
    await worker.tend();
    expect(await worker.status()).toEqual({ state: 'asleep', lookout: 'ok', version: 'v1' });
  });

  it('is down when the recurring jobs are long overdue (the cron does not run)', async () => {
    const worker = await sleeping({ wakeInSeconds: -16 * 60 });
    expect((await worker.status()).state).toBe('down');
  });

  it('is down after a deploy until the new worker has been up, although the old one slept', async () => {
    const worker = await sleeping();
    await worker.set({ image: 'registry.example/server@sha256:2' });
    expect((await worker.status()).state).toBe('down');
    expect(await worker.tend()).toBe('asleep');
    expect(await worker.seen()).toMatchObject({ starts: 2 }); // it proved itself first
    expect((await worker.status()).state).toBe('asleep');
  });

  it('stays down after a deploy with a worker that cannot start, however often the cron tries', async () => {
    const worker = await sleeping();
    await worker.set({ image: 'registry.example/server@sha256:2', dies: true });
    for (let i = 0; i < 3; i++) {
      expect(await worker.tendOrError()).toContain('Error');
      expect((await worker.status()).state).toBe('down');
    }
    expect((await worker.seen()).starts).toBe(4);
  });

  it('is down after a deploy while the old worker still runs', async () => {
    const worker = await sleeping();
    await worker.set({ sleepIn: 600 });
    await upload(worker, 'photo');
    await finished(worker, ['photo']);
    await worker.set({ image: 'registry.example/server@sha256:3' });
    expect((await worker.status()).state).toBe('down');
  });
});

describe('OPENPHOTOS_WORKER_SLEEP=off', () => {
  it('keeps the worker up, never asks it to stop, and does not read the queue', async () => {
    const worker = namespace.getByName('always-on');
    expect(await worker.tend()).toBe('running');
    expect(await worker.tend()).toBe('running');
    expect(await worker.seen()).toMatchObject({ starts: 1, running: true, lookups: [], alarmIn: null });
    expect(await worker.status()).toEqual({ state: 'running', version: 'v1' });
    await worker.crash();
    expect(await worker.status()).toEqual({ state: 'down', version: 'v1' });
    expect(await worker.tend()).toBe('running');
  });
});
