// Temporary: the numbers of the pull request. Removed before it is merged.
import { Client } from 'pg';
import { expect, it, vi } from 'vitest';
import { dbHarness, describeDb } from './harness.ts';

describeDb('measure', () => {
  it('counts', async () => {
    const h = await dbHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'true' });
    const { cookie } = await h.setup();
    let trips = 0;
    const query = Client.prototype.query as (...args: unknown[]) => unknown;
    vi.spyOn(Client.prototype, 'query').mockImplementation(function (this: Client, ...args: unknown[]) {
      trips += 1;
      return query.apply(this, args);
    } as never);
    const lines: string[] = [];
    const count = async (name: string, path: string, session?: string) => {
      trips = 0;
      const reply = await h.send('GET', path, { cookie: session });
      expect(reply.status).toBe(200);
      lines.push(`MEASURED ${name}: ${trips}`);
    };
    const quiet = () => h.pool.query('UPDATE rate_limits SET last_request = last_request - 120000');
    for (const [name, path, session] of [
      ['get-session', '/get-session', cookie],
      ['get-session, signed out', '/get-session', undefined],
      ['setup status', '/setup/status', undefined],
    ] as const) {
      await count(`${name}, first ever`, path, session);
      await count(`${name}, within a minute`, path, session);
      await quiet();
      await count(`${name}, after a quiet minute`, path, session);
    }
    await quiet();
    await h.pool.query("UPDATE sessions SET expires_at = now() + interval '28 days'");
    await count('get-session, once a day', '/get-session', cookie);
    process.stdout.write(`${lines.join('\n')}\n`);
    vi.restoreAllMocks();
    await h.close();
  });
});
