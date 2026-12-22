// The Worker under test (test/wrangler.test.jsonc): src/index.ts, plus a Durable Object that runs
// the real ApiContainer proxy code in front of a fake container, so a test can send a download
// through edge -> Durable Object stub -> ServiceContainer.fetch -> container port.

import { ApiContainer } from '../src/containers';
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
      monitor: () => new Promise<void>(() => {}),
      setInactivityTimeout: async (ms: number) => {
        this.seen.idleTimeouts.push(ms);
      },
      getTcpPort: () => ({ fetch: async (url: string) => this.answer(new URL(url)) }),
    } as unknown as Container;
  }

  stats(): FakeStats {
    return this.seen;
  }

  private answer(url: URL): Response {
    if (url.pathname === '/api/health') return new Response('ok'); // the readiness check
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
