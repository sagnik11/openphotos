import { env } from 'cloudflare:workers';
import type { WorkerStatus } from '../src/containers';
import { handle, type Upstream, type Upstreams } from '../src/edge';
import type { Env } from '../src/env';

/** The test Worker's bindings and vars (test/wrangler.test.jsonc). */
export const testEnv = env as unknown as Env;

export const ORIGIN = 'https://photos.example.com';
export const MiB = 1024 * 1024;

export type Service = 'auth' | 'api';
export interface Call {
  service: Service;
  request: Request;
}

/**
 * Stand-ins for the auth and api containers: they record what reached them and answer with
 * `respond` (by default a small JSON body naming the service).
 */
export function fakeUpstreams(
  respond: (request: Request, service: Service) => Response | Promise<Response> = (_request, service) => Response.json({ service }),
  workerStatus: () => Promise<WorkerStatus> = async () => ({ state: 'running' }),
): { calls: Call[]; wakes: number[]; upstreams: Upstreams } {
  const calls: Call[] = [];
  /** One entry per wakeWorker(): how many requests had reached a container by then. */
  const wakes: number[] = [];
  const upstream = (service: Service): Upstream => ({
    async fetch(request) {
      calls.push({ service, request });
      return respond(request, service);
    },
  });
  const wakeWorker = () => void wakes.push(calls.length);
  return { calls, wakes, upstreams: { auth: () => upstream('auth'), api: () => upstream('api'), workerStatus, wakeWorker } };
}

export function send(
  path: string,
  init?: RequestInit,
  fake = fakeUpstreams(),
  environment: Env = testEnv,
): Promise<Response> & { fake: typeof fake } {
  const url = path.startsWith('http') ? path : ORIGIN + path;
  const promise = handle(new Request(url, init), environment, fake.upstreams);
  return Object.assign(promise, { fake });
}

export const text = (bytes: Uint8Array | undefined) => new TextDecoder().decode(bytes);

/** Fails instead of hanging when a read waits for data the code under test holds back. */
export async function within<T>(promise: Promise<T>, ms: number, what: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => reject(new Error(`timed out after ${ms} ms: ${what}`)), ms);
  });
  try {
    return await Promise.race([promise, timeout]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}
