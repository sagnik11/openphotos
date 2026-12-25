// The optional repository variables are named in several places: the table in
// docs/deploy-cloudflare.md section 15, the deploy workflow, the comment in wrangler.jsonc and
// src/env.ts. This keeps them from drifting apart, and pins which container reads which.
import { describe, expect, it } from 'vitest';
import workflow from '../../.github/workflows/deploy-cloudflare.yml?raw';
import guide from '../../docs/deploy-cloudflare.md?raw';
import { configFingerprint } from '../src/containers';
import { apiEnv, authEnv, workerEnv, type Env } from '../src/env';
import wrangler from '../wrangler.jsonc?raw';

const section = guide.slice(guide.indexOf('## 15. Optional settings'), guide.indexOf('## 16. Costs'));
const documented = section
  .split('\n')
  .filter((line) => line.startsWith('| `'))
  .flatMap((line) => line.split('|')[1]!.match(/OPENPHOTOS_[A-Z0-9_]+/g) ?? []);

/** Decides whether the workflow deploys at all; never passed to the Worker. */
const WORKFLOW_ONLY = ['OPENPHOTOS_CLOUDFLARE_DEPLOY'];
const passed = documented.filter((name) => !WORKFLOW_ONLY.includes(name)).sort();

const settings = {
  OPENPHOTOS_PUBLIC_URL: 'https://photos.example.com',
  OPENPHOTOS_DATABASE_URL: 'postgresql://u:p@db.example.com:5432/openphotos',
  BETTER_AUTH_SECRET: 's'.repeat(40),
  OPENPHOTOS_MASTER_KEY: 'OPK1-AAAAA',
} as unknown as Env;

const SERVICES = ['auth', 'api', 'worker'] as const;
type Service = (typeof SERVICES)[number];
const containers = (env: Env) => ({ auth: authEnv(env), api: apiEnv(env), worker: workerEnv(env) });

/** Which container gets which variable, when it is set. */
const READERS: Record<string, Service[]> = {
  OPENPHOTOS_AUTH_DB_POOL_MAX: ['auth'],
  OPENPHOTOS_DB_POOL_SIZE: ['api', 'worker'],
  OPENPHOTOS_DB_MAX_OVERFLOW: ['api', 'worker'],
  OPENPHOTOS_MEMBERS_CAN_INVITE: ['api', 'worker'],
  OPENPHOTOS_TRASH_RETENTION_DAYS: ['api', 'worker'],
  OPENPHOTOS_DOWNLOAD_MAX_FILES: ['api'],
  OPENPHOTOS_DOWNLOAD_LINK_SECONDS: ['api'],
  OPENPHOTOS_TILES: ['worker'],
  OPENPHOTOS_TILES_MIN_LONG_EDGE: ['worker'],
  OPENPHOTOS_TILES_MAX_TILES: ['worker'],
  OPENPHOTOS_TILES_TIMEOUT_SECONDS: ['worker'],
  OPENPHOTOS_TILES_SECONDS_PER_MP: ['worker'],
  OPENPHOTOS_TILES_BACKFILL_BATCH: ['worker'],
  OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES: ['worker'],
  OPENPHOTOS_SMART_SEARCH: ['api', 'worker'],
  OPENPHOTOS_FACES: ['api', 'worker'],
  OPENPHOTOS_TEXT: ['api', 'worker'],
  OPENPHOTOS_AGENTS: ['auth', 'api'],
  OPENPHOTOS_WORKER_MAX_CONCURRENCY: ['worker'],
  OPENPHOTOS_WORKER_IDLE_MINUTES: ['worker'],
  OPENPHOTOS_WORKER_WAKE_MINUTES: ['worker'],
  // Not passed on as they are: they pick the worker's instance type, restart the containers, decide
  // whether the worker sleeps (test/env.test.ts) and where all of them run (test/placement.test.ts).
  OPENPHOTOS_WORKER_INSTANCE: [],
  OPENPHOTOS_RESTART: [],
  OPENPHOTOS_WORKER_SLEEP: [],
  OPENPHOTOS_SERVER_LOCATION: [],
};

describe('optional settings', () => {
  it('are documented in the guide, one for one with the containers that read them', () => {
    expect(passed).toEqual(Object.keys(READERS).sort());
  });

  it('are all handed over by the deploy workflow, from the repository variable to --var', () => {
    const mapped = [...workflow.matchAll(/^\s+(OPENPHOTOS_[A-Z0-9_]+): \$\{\{ vars\.\1 \}\}\r?$/gm)].map((m) => m[1]!);
    // OPENPHOTOS_DOMAIN is a required setting of its own.
    expect(mapped.filter((name) => name !== 'OPENPHOTOS_DOMAIN').sort()).toEqual(passed);
    const loop = /for name in ([\s\S]*?); do/.exec(workflow)![1]!;
    expect([...loop.match(/OPENPHOTOS_[A-Z0-9_]+/g)!].sort()).toEqual(passed);
  });

  it('are listed in the comments of wrangler.jsonc and of the workflow', () => {
    const header = workflow.slice(0, workflow.indexOf('\non:'));
    for (const name of passed) {
      expect(wrangler, `wrangler.jsonc: ${name}`).toMatch(new RegExp(`//.*\\b${name}\\b`));
      expect(header, `workflow header: ${name}`).toMatch(new RegExp(`#.*\\b${name}\\b`));
    }
  });

  for (const [name, readers] of Object.entries(READERS)) {
    if (readers.length === 0) continue;
    it(`${name} reaches ${readers.join(' and ')} only, and only when set`, () => {
      const set = containers({ ...settings, [name]: '2' } as Env);
      for (const service of SERVICES) {
        if (readers.includes(service)) expect(set[service][name]).toBe('2');
        else expect(set[service]).not.toHaveProperty(name);
      }
      // The worker's job slots are the one variable with a value of the edge's own.
      if (name === 'OPENPHOTOS_WORKER_MAX_CONCURRENCY') return;
      for (const unset of [undefined, '', '  ']) {
        const env = containers({ ...settings, [name]: unset } as Env);
        for (const service of SERVICES) expect(env[service]).not.toHaveProperty(name);
      }
    });
  }

  it('leave the containers as they were when empty, so a deploy does not restart them for it', async () => {
    const empty = Object.fromEntries(Object.keys(READERS).map((name) => [name, '']));
    for (const env of [authEnv, apiEnv, workerEnv]) {
      const options = (from: Env): ContainerStartupOptions => ({ image: 'x', instance: 'basic', env: env(from), enableInternet: true });
      expect(await configFingerprint(options({ ...settings, ...empty }))).toBe(await configFingerprint(options(settings)));
    }
  });
});
