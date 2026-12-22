// ZIP downloads through the whole path inside the Workers runtime: the edge (handle), a Durable
// Object stub, the real ServiceContainer.fetch and a fake container port (test/worker.ts).
import { describe, expect, it } from 'vitest';
import { API_SPEC } from '../src/containers';
import { handle, type Upstreams } from '../src/edge';
import { MiB, ORIGIN, testEnv, within } from './helpers';
import type { FakeApiContainer } from './worker';

const namespace = (testEnv as unknown as { FAKE_API: DurableObjectNamespace<FakeApiContainer> }).FAKE_API;

function download(name: string, query: string) {
  const stub = namespace.getByName(name);
  const upstreams: Upstreams = { auth: () => stub, api: () => stub, workerStatus: async () => ({ state: 'running' }), wakeWorker: () => {} };
  const response = handle(new Request(`${ORIGIN}/api/downloads/token?${query}`), testEnv, upstreams);
  return { stub, response };
}

/** Reads to the end, checking each piece against its position, and keeps nothing. */
async function drain(reader: ReadableStreamDefaultReader<Uint8Array>, offset = 0): Promise<number> {
  for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) {
    const { value } = chunk;
    if (value.byteLength === 0) continue;
    const at = (i: number) => Math.floor((offset + i) / MiB) % 256;
    const last = value.byteLength - 1;
    if (value[0] !== at(0) || value[last] !== at(last)) throw new Error(`wrong bytes near offset ${offset}`);
    offset += value.byteLength;
  }
  return offset;
}

describe('ZIP downloads stream from the container to the client', () => {
  // More than the Worker's 128 MB memory limit. Local workerd does not enforce that limit, so the
  // test measures how far the container runs ahead of a client that has stopped reading.
  const chunks = 192;

  for (const [title, query] of [
    ['with a Content-Length', `chunks=${chunks}&length=1`],
    ['of unknown length (chunked)', `chunks=${chunks}`],
  ] as const) {
    it(`passes ${chunks} MiB ${title}, byte for byte, without buffering it`, { timeout: 60_000 }, async () => {
      const { stub, response: pending } = download(title, query);
      const response = await pending;
      expect(response.status).toBe(200);
      expect(response.headers.get('content-type')).toBe('application/zip');
      expect(response.headers.get('content-disposition')).toBe('attachment; filename="Holiday.zip"');
      expect(response.headers.get('content-length')).toBe(query.includes('length') ? String(chunks * MiB) : null);

      const reader = response.body!.getReader();
      const first = await reader.read();
      expect(first.done).toBe(false);
      // The client stops reading: backpressure has to reach the container.
      await new Promise((resolve) => setTimeout(resolve, 500));
      const ahead = await stub.stats();
      expect(ahead.completed).toBe(false);
      expect(ahead.produced).toBeLessThan(32 * MiB);

      expect(await drain(reader, first.value!.byteLength)).toBe(chunks * MiB);
      expect((await stub.stats()).completed).toBe(true);
    });
  }

  it('stops the container from sending when the client cancels', async () => {
    const { stub, response } = download('cancel', `chunks=${chunks}`);
    const reader = (await response).body!.getReader();
    await reader.read();
    await reader.cancel('the user cancelled the download');
    const cancelled = async () => {
      while (!(await stub.stats()).cancelled) await new Promise((resolve) => setTimeout(resolve, 20));
    };
    await within(cancelled(), 5_000, 'the cancellation reaching the container');
    const after = await stub.stats();
    expect(after.completed).toBe(false);
    expect(after.produced).toBeLessThan(32 * MiB);
  });

  it('fails the download when the container breaks off, rather than ending it cleanly', async () => {
    const { response } = download('broken', 'chunks=8&failAfter=3');
    const reader = (await response).body!.getReader();
    await expect(drain(reader)).rejects.toThrow();
  });

  it('starts the container once, with the idle timeout that applies once no request is left', async () => {
    const first = download('idle', 'chunks=2');
    await (await first.response).arrayBuffer();
    await (await download('idle', 'chunks=2').response).arrayBuffer();
    const stats = await first.stub.stats();
    expect(stats.starts).toBe(1);
    expect(new Set(stats.idleTimeouts)).toEqual(new Set([API_SPEC.idleMs]));
  });
});
