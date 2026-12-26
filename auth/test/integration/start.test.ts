// What the start of the app costs: the database may be far away (230 ms there and back), and the
// photos wait for GET /get-session. Rate limiting is on, as in production.
import { Client } from 'pg';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { unsignLikeFastApi, type Reply } from '../helpers.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

const DAY = 24 * 60 * 60 * 1000;

describeDb('the start of the app', () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };
  let trips = 0;

  beforeAll(async () => {
    h = await dbHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'true' });
    owner = await h.setup();
  });

  afterAll(async () => {
    await h.close();
  });

  beforeEach(() => {
    const query = Client.prototype.query as (...args: unknown[]) => unknown;
    vi.spyOn(Client.prototype, 'query').mockImplementation(function (this: Client, ...args: unknown[]) {
      trips += 1;
      return query.apply(this, args);
    } as never);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  /** The answer and the statements it took: each waits for the one before. */
  async function cost(method: string, path: string, cookie?: string): Promise<[number, Reply]> {
    trips = 0;
    const reply = await h.send(method, path, { cookie });
    return [trips, reply];
  }

  const token = () => unsignLikeFastApi(owner.cookie.slice(owner.cookie.indexOf('=') + 1), h.config.secret)!;
  const expiry = async () => new Date((await h.pool.query('SELECT expires_at FROM sessions WHERE token = $1', [token()])).rows[0].expires_at).getTime();

  it('reads the session and its user in one round trip', async () => {
    const [first, reply] = await cost('GET', '/get-session', owner.cookie);
    expect(reply.body.user).toMatchObject({ id: owner.id, role: 'owner', email: 'owner@example.test', name: 'Olive Owner' });
    expect(reply.body.session).toMatchObject({ userId: owner.id });
    expect(first).toBe(1);
    expect((await cost('GET', '/get-session', owner.cookie))[0]).toBe(1);
  });

  it('asks the database nothing for a visitor without a session', async () => {
    const [asked, reply] = await cost('GET', '/get-session');
    expect(reply.body).toBeNull();
    expect(asked).toBe(0);
  });

  it('looks for the owner until there is one, and never again', async () => {
    expect((await cost('GET', '/setup/status'))[0]).toBeLessThanOrEqual(1);
    const [asked, reply] = await cost('GET', '/setup/status');
    expect(reply.body).toEqual({ needsSetup: false, setupTokenRequired: true, mail: false });
    expect(asked).toBe(0);
  });

  it('moves the expiry after the answer, not before it', async () => {
    const due = Date.now() + 28 * DAY;
    await h.pool.query('UPDATE sessions SET expires_at = $2 WHERE token = $1', [token(), new Date(due)]);
    const [asked, reply] = await cost('GET', '/get-session', owner.cookie);
    expect(reply.body).toMatchObject({ needsRefresh: true, user: { id: owner.id } });
    expect(asked).toBe(1);
    expect(await expiry()).toBe(due);

    const [, moved] = await cost('POST', '/get-session', owner.cookie);
    expect(moved.body.user.id).toBe(owner.id);
    expect(moved.sessionCookie).toBe(owner.cookie); // the cookie lives as long as the session
    expect(await expiry()).toBeGreaterThan(Date.now() + 29 * DAY);
    expect((await h.send('GET', '/get-session', { cookie: owner.cookie })).body.needsRefresh).toBe(false);
  });

  it('knows at once that a session has ended', async () => {
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    const session = async () => (await h.send('GET', '/get-session', { cookie: member.cookie })).body;
    expect((await session()).user.id).toBe(member.id);

    await h.pool.query('UPDATE sessions SET expires_at = $2 WHERE user_id = $1', [member.id, new Date(Date.now() - 1000)]);
    expect(await session()).toBeNull();
    const late = await h.send('POST', '/get-session', { cookie: member.cookie });
    expect(late.body).toBeNull(); // an expired session is not brought back

    const again = await h.signIn('member@example.test');
    member.cookie = again.sessionCookie!;
    expect((await session()).user.id).toBe(member.id);
    const banned = await h.send('POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: member.id } });
    expect(banned.status).toBe(200);
    expect(await session()).toBeNull();
    expect((await h.send('POST', '/get-session', { cookie: member.cookie })).body).toBeNull();
  });

  it('still limits these routes, without the database, and the others in it', async () => {
    const ip = '198.51.100.77';
    const statuses: number[] = [];
    for (let i = 0; i < 101; i++) statuses.push((await h.send('GET', '/get-session', { ip })).status);
    expect(statuses.slice(0, 100).every((status) => status === 200)).toBe(true);
    expect(statuses[100]).toBe(429);
    trips = 0;
    const refused = await h.send('GET', '/get-session', { ip, cookie: owner.cookie });
    expect(refused.status).toBe(429);
    expect(Number(refused.headers.get('x-retry-after'))).toBeGreaterThan(0);
    expect(trips).toBe(0);
    expect((await h.send('GET', '/get-session', { cookie: owner.cookie })).status).toBe(200); // another address

    const keys = (await h.pool.query('SELECT key FROM rate_limits')).rows.map((row) => String(row.key));
    expect(keys.some((key) => key.includes('get-session') || key.includes('setup/status'))).toBe(false);
    expect(keys.some((key) => key.includes('/sign-in/email'))).toBe(true);
  });
});
