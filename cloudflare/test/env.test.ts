import { describe, expect, it } from 'vitest';
import { API_SPEC, AUTH_SPEC, buildStartOptions, configFingerprint, WORKER_SPEC, type WorkerStatus } from '../src/containers';
import { apiEnv, authEnv, missingSettings, workerEnv, workerSleeps, type Env } from '../src/env';
import { tendWorker } from '../src/index';
import { assertStartable } from './startLimits';

const settings = {
  OPENPHOTOS_PUBLIC_URL: 'https://photos.example.com',
  OPENPHOTOS_DATABASE_URL: 'postgresql+psycopg://u:p@db.example.com:5432/openphotos?sslmode=verify-full',
  BETTER_AUTH_SECRET: 's'.repeat(40),
  OPENPHOTOS_MASTER_KEY: 'OPK1-AAAAA',
  OPENPHOTOS_SETUP_TOKEN: 't'.repeat(24),
  OPENPHOTOS_SMTP_HOST: 'smtp.example.com',
  OPENPHOTOS_SMTP_PASSWORD: 'mail-secret',
  OPENPHOTOS_SMTP_PORT: '',
  OPENPHOTOS_MEMBERS_CAN_INVITE: 'false',
} as unknown as Env;

describe('container environments (compose.yml, per service)', () => {
  it('auth: database, auth secret, public URL, setup token; never the master key', () => {
    const env = authEnv(settings);
    expect(env).toMatchObject({
      OPENPHOTOS_ENVIRONMENT: 'production',
      OPENPHOTOS_DATABASE_URL: settings.OPENPHOTOS_DATABASE_URL,
      BETTER_AUTH_SECRET: settings.BETTER_AUTH_SECRET,
      OPENPHOTOS_PUBLIC_URL: 'https://photos.example.com',
      OPENPHOTOS_SETUP_TOKEN: settings.OPENPHOTOS_SETUP_TOKEN,
      OPENPHOTOS_FORWARDED_ALLOW_IPS: '*',
      OPENPHOTOS_LOG_FORMAT: 'json',
    });
    expect(env).not.toHaveProperty('OPENPHOTOS_MASTER_KEY');
    expect(env).not.toHaveProperty('OPENPHOTOS_SMTP_PASSWORD');
  });

  it('auth: learns that there is mail, and nothing else about it', () => {
    const mail = {
      ...settings,
      OPENPHOTOS_SMTP_PORT: '465',
      OPENPHOTOS_SMTP_USER: 'api_token',
      OPENPHOTOS_SMTP_FROM: 'photos@example.com',
    } as Env;
    const { OPENPHOTOS_MAIL, ...rest } = authEnv(mail);
    expect(OPENPHOTOS_MAIL).toBe('on');
    expect(rest).toEqual(authEnv(settings)); // a server without a sender sends none
    expect(JSON.stringify(rest)).not.toMatch(/smtp|mail-secret|api_token/i);
    // As the server decides it (config.py, smtp_enabled): the host and the sender.
    for (const name of ['OPENPHOTOS_SMTP_HOST', 'OPENPHOTOS_SMTP_FROM']) {
      expect(authEnv({ ...mail, [name]: ' ' } as Env)).not.toHaveProperty('OPENPHOTOS_MAIL');
    }
  });

  it('api: master key, mail; no ciphertext cache (no persistent disk)', () => {
    const env = apiEnv(settings);
    expect(env).toMatchObject({
      OPENPHOTOS_MASTER_KEY: 'OPK1-AAAAA',
      BETTER_AUTH_SECRET: settings.BETTER_AUTH_SECRET,
      OPENPHOTOS_SMTP_HOST: 'smtp.example.com',
      OPENPHOTOS_SMTP_PASSWORD: 'mail-secret',
      OPENPHOTOS_FORWARDED_ALLOW_IPS: '*',
    });
    expect(env).not.toHaveProperty('OPENPHOTOS_CIPHERTEXT_CACHE_DIR');
    expect(env).not.toHaveProperty('OPENPHOTOS_MASTER_KEY_FILE');
    expect(env).not.toHaveProperty('OPENPHOTOS_SETUP_TOKEN');
    // Empty settings are left out, so the server's defaults apply.
    expect(env).not.toHaveProperty('OPENPHOTOS_SMTP_PORT');
  });

  it('worker: master key, scratch on disk, health port; no auth secret, no listener settings', () => {
    const env = workerEnv(settings);
    expect(env).toMatchObject({
      OPENPHOTOS_MASTER_KEY: 'OPK1-AAAAA',
      OPENPHOTOS_SCRATCH_DIR: '/var/lib/openphotos/scratch',
      OPENPHOTOS_WORKER_HEALTH_PORT: '8082',
      OPENPHOTOS_WORKER_MAX_CONCURRENCY: '3',
    });
    expect(env).not.toHaveProperty('BETTER_AUTH_SECRET');
    expect(env).not.toHaveProperty('OPENPHOTOS_FORWARDED_ALLOW_IPS');
  });

  it('lets repository variables override the tuning defaults', () => {
    const tuned = { ...settings, OPENPHOTOS_WORKER_MAX_CONCURRENCY: '2', OPENPHOTOS_DB_POOL_SIZE: '4' } as Env;
    expect(workerEnv(tuned)).toMatchObject({ OPENPHOTOS_WORKER_MAX_CONCURRENCY: '2', OPENPHOTOS_DB_POOL_SIZE: '4' });
    expect(apiEnv(tuned)).toMatchObject({ OPENPHOTOS_DB_POOL_SIZE: '4' });
    // The auth service has a pool setting of its own and ignores the Python ones.
    const auth = authEnv({ ...tuned, OPENPHOTOS_AUTH_DB_POOL_MAX: '3' } as Env);
    expect(auth).toMatchObject({ OPENPHOTOS_AUTH_DB_POOL_MAX: '3' });
    expect(auth).not.toHaveProperty('OPENPHOTOS_DB_POOL_SIZE');
  });

  it('let the worker sleep unless it is switched off, and tell all three', () => {
    const on = (value?: string) => ({ ...settings, OPENPHOTOS_WORKER_SLEEP: value }) as Env;
    for (const value of [undefined, '', 'on', 'nonsense']) {
      expect(workerSleeps(on(value))).toBe(true);
      expect(apiEnv(on(value))).toMatchObject({ OPENPHOTOS_WORKER_SLEEP: 'on' });
      expect(workerEnv(on(value))).toMatchObject({ OPENPHOTOS_WORKER_SLEEP: 'on' });
      expect(authEnv(on(value))).toMatchObject({ OPENPHOTOS_WORKER_SLEEP: 'on' });
    }
    // Off is the server's default: the containers start as they did before there was a setting.
    expect(workerSleeps(on(' off '))).toBe(false);
    expect(apiEnv(on('off'))).not.toHaveProperty('OPENPHOTOS_WORKER_SLEEP');
    expect(workerEnv(on('off'))).not.toHaveProperty('OPENPHOTOS_WORKER_SLEEP');
    expect(authEnv(on('off'))).not.toHaveProperty('OPENPHOTOS_WORKER_SLEEP');
  });

  it('pass the next master key to the api and the worker while it is set, never to auth', async () => {
    const rotating = { ...settings, OPENPHOTOS_MASTER_KEY_NEXT: 'OPK1-BBBBB' } as Env;
    for (const [build, spec] of [[apiEnv, API_SPEC], [workerEnv, WORKER_SPEC]] as const) {
      expect(build(rotating)).toMatchObject({ OPENPHOTOS_MASTER_KEY: 'OPK1-AAAAA', OPENPHOTOS_MASTER_KEY_NEXT: 'OPK1-BBBBB' });
      expect(build(settings)).not.toHaveProperty('OPENPHOTOS_MASTER_KEY_NEXT');
      // Adding, replacing or removing it restarts the container; without it nothing changes.
      const print = async (env: Env) => configFingerprint(await buildStartOptions(spec, 'image', env));
      expect(await print(rotating)).not.toBe(await print(settings));
      expect(await print({ ...settings, OPENPHOTOS_MASTER_KEY_NEXT: '' } as Env)).toBe(await print(settings));
    }
    expect(authEnv(rotating)).toEqual(authEnv(settings));
    expect(missingSettings(settings, 'api')).toEqual([]);
  });

  it('names what is missing', () => {
    expect(missingSettings({} as Env, 'worker')).toEqual(['OPENPHOTOS_DATABASE_URL', 'OPENPHOTOS_PUBLIC_URL', 'OPENPHOTOS_MASTER_KEY']);
    expect(missingSettings(settings, 'api')).toEqual([]);
    expect(missingSettings({ ...settings, BETTER_AUTH_SECRET: ' ' } as Env, 'auth')).toEqual(['BETTER_AUTH_SECRET']);
  });
});

describe('container specs', () => {
  it('size the instances: auth basic, api standard-2, worker standard-4', () => {
    const specs = [AUTH_SPEC, API_SPEC, WORKER_SPEC];
    expect(specs.map((spec) => spec.instance(settings))).toEqual(['basic', 'standard-2', 'standard-4']);
    expect([AUTH_SPEC.port, API_SPEC.port, WORKER_SPEC.port]).toEqual([8081, 8080, 8082]);
    expect(WORKER_SPEC.entrypoint).toEqual(['worker']);
    expect(AUTH_SPEC.image).toBe('auth');
    expect(API_SPEC.image).toBe(WORKER_SPEC.image);
    // The timeout never stops the worker, only its own agreement does; the platform maximum is 6 hours.
    expect(WORKER_SPEC.idleMs).toBe(6 * 3_600_000);
    expect(API_SPEC.idleMs).toBeGreaterThanOrEqual(30 * 60_000);
  });

  it('start with options Cloudflare accepts', async () => {
    const image = `registry.cloudflare.com/${'a'.repeat(32)}/openphotos@sha256:${'0'.repeat(64)}`;
    for (const spec of [AUTH_SPEC, API_SPEC, WORKER_SPEC]) {
      const options = await buildStartOptions(spec, image, settings);
      expect(() => assertStartable(options)).not.toThrow();
      expect(Object.values(options.labels ?? {})).toEqual([expect.stringMatching(/^[0-9a-f]{32}$/)]);
    }
    // The first live deploy failed on this: a 17-byte label name.
    expect(() => assertStartable({ image, labels: { 'openphotos-config': 'x' } })).toThrow('1 to 16 bytes');
  });

  it('fingerprint the start options, so a changed secret or image restarts the container', async () => {
    const base: ContainerStartupOptions = { image: 'registry/x@sha256:1', instance: 'basic', env: { A: '1', B: '2' }, enableInternet: true };
    const same = await configFingerprint({ ...base, env: { B: '2', A: '1' }, labels: { x: 'y' } });
    expect(same).toBe(await configFingerprint(base));
    expect(same).toMatch(/^[0-9a-f]{32}$/);
    expect(await configFingerprint({ ...base, env: { A: '1', B: '3' } })).not.toBe(same);
    expect(await configFingerprint({ ...base, image: 'registry/x@sha256:2' })).not.toBe(same);
    // OPENPHOTOS_RESTART: a new value restarts the containers without any other change.
    expect(await configFingerprint(base, '2026-12-22')).not.toBe(same);
  });

  it('let the owner size the worker, with job slots that fit the instance', () => {
    const sized = (type?: string) => ({ ...settings, OPENPHOTOS_WORKER_INSTANCE: type }) as Env;
    expect(WORKER_SPEC.instance(sized('standard-2'))).toBe('standard-2');
    expect(workerEnv(sized('standard-2'))).toMatchObject({ OPENPHOTOS_WORKER_MAX_CONCURRENCY: '1' });
    expect(workerEnv(sized('standard-3'))).toMatchObject({ OPENPHOTOS_WORKER_MAX_CONCURRENCY: '2' });
    // Both can say what indexing costs, by the instance type.
    for (const build of [apiEnv, workerEnv]) {
      expect(build(sized('standard-3'))).toMatchObject({ OPENPHOTOS_WORKER_PRICE: 'cloudflare/standard-3' });
      expect(build(settings)).toMatchObject({ OPENPHOTOS_WORKER_PRICE: 'cloudflare/standard-4' });
    }
    // Unknown or empty: the default. basic is too small for RAW decoding and is not offered.
    expect(WORKER_SPEC.instance(sized('basic'))).toBe('standard-4');
    expect(WORKER_SPEC.instance(sized(''))).toBe('standard-4');
    // An explicit slot count still wins.
    const pinned = { ...sized('standard-3'), OPENPHOTOS_WORKER_MAX_CONCURRENCY: '1' } as Env;
    expect(workerEnv(pinned)).toMatchObject({ OPENPHOTOS_WORKER_MAX_CONCURRENCY: '1' });
  });
});

describe('the Cron Trigger', () => {
  function namespace(state: WorkerStatus['state']) {
    const names: string[] = [];
    return {
      names,
      WORKER: {
        getByName(name: string) {
          names.push(name);
          return { tend: async () => state };
        },
      },
    };
  }

  it('tends the single worker instance; asleep is as good as running', async () => {
    for (const [state, healthy] of [['running', true], ['asleep', true], ['down', false]] as const) {
      const ns = namespace(state);
      expect(await tendWorker({ ...settings, WORKER: ns.WORKER } as unknown as Env)).toBe(healthy);
      expect(ns.names).toEqual(['main']);
    }
  });

  it('does not start the worker before the secrets are set', async () => {
    const ns = namespace('running');
    expect(await tendWorker({ WORKER: ns.WORKER } as unknown as Env)).toBe(false);
    expect(ns.names).toEqual([]);
  });
});
