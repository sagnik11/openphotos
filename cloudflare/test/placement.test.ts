// Moving the containers (OPENPHOTOS_SERVER_LOCATION): the names and hints of the objects, and the
// handover between two objects, with the real container classes over the fakes of test/worker.ts.
// The Workers runtime of the tests knows no jurisdictions, so the handover uses places without one.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { instanceAt, placeOf, PLACES, serverPlace } from '../src/placement';
import { ORIGIN, testEnv } from './helpers';
import type { FakeApiContainer, FakeWorkerContainer } from './worker';

const { FAKE_WORKER, FAKE_API } = testEnv as unknown as {
  FAKE_WORKER: DurableObjectNamespace<FakeWorkerContainer>;
  FAKE_API: DurableObjectNamespace<FakeApiContainer>;
};

describe('the object for a place', () => {
  it('is the one there has always been when nothing is set', () => {
    expect(serverPlace({})).toBe('');
    expect(serverPlace({ OPENPHOTOS_SERVER_LOCATION: ' ' })).toBe('');
    const getByName = vi.fn();
    instanceAt({ getByName } as unknown as DurableObjectNamespace, '');
    expect(getByName.mock.calls).toEqual([['main']]);
  });

  it('is created there, and bound to the jurisdiction that keeps its container there', () => {
    const calls: unknown[] = [];
    const namespace = (within: string) => ({
      getByName: (...args: unknown[]) => void calls.push([within, ...args]),
      jurisdiction: namespace,
    });
    for (const place of ['enam', 'weur', 'apac'] as const) {
      instanceAt(namespace('') as unknown as DurableObjectNamespace, place);
    }
    expect(calls).toEqual([
      ['us', 'main-enam', { locationHint: 'enam' }],
      ['eu', 'main-weur', { locationHint: 'weur' }],
      ['', 'main-apac', { locationHint: 'apac' }],
    ]);
  });

  it('knows its place from its name', () => {
    for (const place of Object.keys(PLACES)) expect(placeOf({ name: `main-${place}` })).toBe(place);
    for (const name of ['main', 'main-', 'main-2', 'other-enam', undefined]) expect(placeOf({ name })).toBe('');
    expect(placeOf({ name: 'main-enam', jurisdiction: 'us' })).toBe('enam');
    expect(() => placeOf({ jurisdiction: 'us' })).toThrow(); // or there would be two default objects
  });

  it('leaves an unknown place to Cloudflare, and says so', () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(serverPlace({ OPENPHOTOS_SERVER_LOCATION: 'virginia' })).toBe('');
    expect(error).toHaveBeenCalledOnce();
    expect(serverPlace({ OPENPHOTOS_SERVER_LOCATION: 'ENAM ' })).toBe('enam');
  });
});

describe('moving the worker', () => {
  const home = FAKE_WORKER.getByName('main');
  const away = FAKE_WORKER.getByName('main-apac');
  const further = FAKE_WORKER.getByName('main-oc');
  const all = [home, away, further];

  beforeEach(async () => {
    for (const worker of all) {
      await worker.forget();
      await worker.set({ sleepIn: 600 });
    }
  });

  const seen = () => Promise.all(all.map((worker) => worker.seen()));
  const running = async () => (await seen()).map((s) => s.running);
  const overlaps = async () => (await seen()).reduce((n, s) => n + s.overlaps, 0);

  it('keeps no record as long as nobody moves it', async () => {
    expect(await home.tend()).toBe('running');
    expect(await home.stored()).not.toContain('holder');
  });

  it('stops the old one before it starts the new one, and goes back the same way', async () => {
    await home.tend();
    expect(await away.tend()).toBe('running');
    expect(await running()).toEqual([false, true, false]);
    expect((await home.seen()).alarmIn).toBeNull(); // nothing left that would start it again
    await home.settle();
    expect(await home.tend()).toBe('running');
    expect(await running()).toEqual([true, false, false]);
    await home.settle();
    await away.tend();
    await home.settle();
    await further.tend(); // from one place to another
    expect(await running()).toEqual([false, false, true]);
    expect(await overlaps()).toBe(0);
  });

  it('moves a worker that sleeps, and it can sleep there', async () => {
    await home.set({ sleepIn: 0 });
    expect(await home.tend()).toBe('asleep');
    await away.set({ sleepIn: 0 });
    expect(await away.tend()).toBe('asleep');
    expect((await away.seen()).starts).toBe(1);
    expect(await away.status()).toMatchObject({ state: 'asleep' });
    expect(await home.stored()).not.toContain('nap');
  });

  it('sends the old version of the edge on to the new place during a deploy', async () => {
    await home.tend();
    await away.tend();
    await home.wake();
    expect(await home.tend()).toBe('running');
    expect(await home.status()).toMatchObject({ state: 'running' });
    expect(await running()).toEqual([false, true, false]);
    expect((await seen()).map((s) => s.starts)).toEqual([1, 1, 0]);
  });

  it('starts nothing when it is not sure that the old one has stopped', async () => {
    await home.tend();
    await home.set({ stuck: true });
    expect(await away.tendOrError()).toContain('no answer');
    expect(await running()).toEqual([true, false, false]);
    await home.set({ stuck: false });
    expect(await away.tend()).toBe('running');
    expect(await running()).toEqual([false, true, false]);
  });

  it('gives up a start that was allowed before the move', async () => {
    await home.set({ startTakes: 500 });
    const starting = home.tendOrError();
    await vi.waitFor(async () => expect(await home.stored()).toContain('startedAt'), { interval: 5 });
    expect(await away.tend()).toBe('running');
    expect(await starting).toContain('moved while it was starting');
    expect(await running()).toEqual([false, true, false]);
    expect((await home.seen()).alarmIn).toBeNull();
  });

  it('leaves a running job its grace period when a restart for a new image is under way', async () => {
    await home.tend();
    await home.busy(true);
    await home.set({ exitTakes: 200, image: 'registry.example/server@sha256:2' });
    await home.recheck();
    const restarting = home.tendOrError();
    await vi.waitFor(async () => expect((await home.seen()).signals).toBe(1), { interval: 5 });
    expect(await away.tend()).toBe('running');
    await restarting;
    expect((await home.seen()).signals).toBe(1);
    expect(await running()).toEqual([false, true, false]);
    expect(await overlaps()).toBe(0);
  });

  it('never runs two, whoever asks and whenever', { timeout: 30_000 }, async () => {
    for (const worker of all) await worker.set({ exitTakes: 3 });
    for (let i = 0; i < 40; i++) {
      await home.settle();
      const asked = [...all, ...all].map(async (worker, n) => {
        await scheduler.wait((i * (n + 3)) % 7);
        return n % 2 ? worker.tendOrError() : worker.wakeOrError();
      });
      await Promise.all(asked);
      expect((await running()).filter(Boolean).length).toBeLessThanOrEqual(1);
    }
    expect(await overlaps()).toBe(0);
    await home.settle();
    expect(await away.tend()).toBe('running');
  });
});

describe('moving the api', () => {
  const home = FAKE_API.getByName('main');
  const away = FAKE_API.getByName('main-apac');
  const where = async (api: DurableObjectStub<FakeApiContainer>, init?: RequestInit) => (await api.fetch(`${ORIGIN}/where`, init)).text();

  it('answers from the holder, whichever object is asked', async () => {
    expect(await where(home)).toBe('main ');
    expect(await where(away)).toBe('main-apac ');
    // Asked in the old place during a deploy: the body is passed on.
    expect(await where(home, { method: 'PUT', body: 'a part of an upload' })).toBe('main-apac a part of an upload');
    expect((await home.stats()).starts).toBe(1);
    await home.settle();
    expect(await where(home)).toBe('main ');
    expect(await where(away)).toBe('main ');
  });
});
