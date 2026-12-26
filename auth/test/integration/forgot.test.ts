// "Forgot password?" against the real tables: what the person asking can see (nothing), what is
// queued for the worker, and what using the link ends.
import { createHash, randomUUID } from 'node:crypto';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { PASSWORD, type Reply, type RequestOptions } from '../helpers.ts';
import { connect, documents, refresh } from '../oauth.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

const NEW_PASSWORD = 'granite-willow-harbour-27';
const WAKE = 'x-openphotos-wake-worker';

interface JobRow {
  id: string;
  stage: string;
  status: string;
  priority: number;
  attempts: number;
  max_attempts: number;
  payload: { kind?: string; reset_token?: string; invite_id?: string; user_id?: string; changed_at?: string };
}

describeDb('forgot password', { timeout: 60_000 }, () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };
  let member: { id: string; cookie: string };

  beforeEach(async () => {
    h = await dbHarness({ OPENPHOTOS_MAIL: 'on', OPENPHOTOS_WORKER_SLEEP: 'on' }, documents().fetchClient as never);
    owner = await h.setup();
    member = await h.invite(owner.cookie, 'member', 'member@example.test');
    // Made by the server on the first visit; every job needs one.
    await h.pool.query("INSERT INTO libraries (id, owner_id, name, key_version) VALUES ($1, $2, 'Library', 1)", [randomUUID(), owner.id]);
  });
  afterEach(() => h.close());

  const ask = (email: string, options: RequestOptions = {}) => h.send('POST', '/forgot-password', { body: { email }, ...options });
  const jobs = async () => (await h.pool.query<JobRow>('SELECT * FROM jobs ORDER BY created_at, id')).rows;
  const tokens = async () => (await jobs()).flatMap((job) => job.payload.reset_token ?? []);
  const inspect = (token: string) => h.send('POST', '/link/inspect', { body: { token } });
  const reset = (token: string, newPassword = NEW_PASSWORD) => h.send('POST', '/link/reset-password', { body: { token, newPassword } });
  /** The only one there is. */
  async function askedFor(email: string): Promise<string> {
    expect((await ask(email)).status).toBe(200);
    const made = await tokens();
    expect(made).toHaveLength(1);
    return made[0]!;
  }

  it('answers the same for every address, and queues one job each time', async () => {
    const disabled = await h.invite(owner.cookie, 'member', 'disabled@example.test');
    expect((await h.send('POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: disabled.id } })).status).toBe(200);
    for (let i = 0; i < 3; i++) await ask('owner@example.test');
    await h.pool.query('DELETE FROM jobs');

    const seen: [Reply, number][] = [];
    for (const email of ['member@example.test', 'nobody@example.test', 'disabled@example.test', 'owner@example.test']) {
      const startedAt = performance.now();
      seen.push([await ask(email), performance.now() - startedAt]);
    }
    const comparable = ({ status, body, headers }: Reply) => ({ status, body, headers: [...headers].filter(([name]) => name !== 'date') });
    for (const [reply, ms] of seen) {
      expect(comparable(reply)).toEqual(comparable(seen[0]![0]));
      expect(reply.status).toBe(200);
      expect(reply.body).toEqual({ status: true });
      expect(reply.headers.get(WAKE)).toBe('1');
      expect(ms).toBeGreaterThan(990); // to the next whole second
    }

    const queued = await jobs();
    expect(queued.map((job) => job.payload.kind)).toEqual(['reset', undefined, undefined, undefined]);
    for (const job of queued) expect(job).toMatchObject({ stage: 'account-email', status: 'queued', priority: 10, attempts: 0, max_attempts: 3 });
    expect(queued.slice(1).map((job) => job.payload)).toEqual([{}, {}, {}]);
    const results = (await h.audits('user.forgot_password')).slice(3);
    expect(results.map((row) => [row.target, row.detail?.result])).toEqual([
      [member.id, 'mail_queued'],
      [null, 'no_account'],
      [disabled.id, 'account_disabled'],
      [owner.id, 'too_many'],
    ]);
    // The addresses that were typed in are kept nowhere.
    const kept = await h.pool.query("SELECT key FROM rate_limits WHERE key LIKE '%example.test%'");
    expect(kept.rows).toEqual([]);
    expect(JSON.stringify(results)).not.toContain('nobody');
  });

  it('works for the owner, who has nobody else to ask', async () => {
    const token = await askedFor('  Owner@Example.test ');
    const done = await reset(token);
    expect(done.status).toBe(200);
    expect(done.body.user).toMatchObject({ id: owner.id, role: 'owner' });
    expect((await h.signIn('owner@example.test', NEW_PASSWORD)).status).toBe(200);
  });

  it('keeps the token only as a hash, for one hour, and in the job', async () => {
    const token = await askedFor('member@example.test');
    const { rows } = await h.pool.query(
      "SELECT id, token_hash, purpose, role, user_id, used_at, extract(epoch FROM expires_at - created_at)::int AS seconds FROM invites WHERE purpose = 'reset'",
    );
    expect(rows).toMatchObject([{ role: 'member', user_id: member.id, used_at: null, seconds: 3600 }]);
    expect(Buffer.from(rows[0].token_hash).equals(createHash('sha256').update(token).digest())).toBe(true);
    expect((await jobs())[0]!.payload.invite_id).toBe(rows[0].id);
    expect(JSON.stringify(await h.audits())).not.toContain(token);
  });

  it('takes nothing from the Host or a forwarded header', async () => {
    const headers = { host: 'evil.example', 'x-forwarded-host': 'evil.example', 'x-forwarded-proto': 'http', forwarded: 'host=evil.example' };
    expect((await ask('member@example.test', { headers })).status).toBe(200);
    // The worker builds the link from its own setting: the job names no address at all.
    const [job] = await jobs();
    expect(Object.keys(job!.payload).sort()).toEqual(['invite_id', 'kind', 'reset_token']);
    expect(JSON.stringify(job)).not.toContain('evil');
  });

  it('changes nothing until the link is used, and looking at it does not use it up', async () => {
    const made = await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    const token = await askedFor('member@example.test');
    for (let i = 0; i < 3; i++) {
      const seen = await inspect(token);
      expect(seen.status).toBe(200);
      expect(seen.body).toMatchObject({ purpose: 'reset', email: 'member@example.test', invitedBy: null });
    }
    expect((await h.send('GET', '/get-session', { cookie: member.cookie })).body.user.id).toBe(member.id);
    expect((await h.signIn('member@example.test', PASSWORD)).status).toBe(200);
    expect((await inspect(made.body.token)).status).toBe(200); // the owner's link
  });

  it('ends every session, connected app and other link when it is used', async () => {
    const made = await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    const app = (await connect(h.handler, member.cookie)).tokens.body.refresh_token as string;
    const others = (await connect(h.handler, owner.cookie)).tokens.body.refresh_token as string;
    await ask('member@example.test');
    await ask('member@example.test');
    const [first, second] = await tokens();
    // Asking again does not end the link before: anybody could do that to somebody.
    expect((await inspect(first!)).status).toBe(200);
    await h.pool.query('DELETE FROM jobs');

    const done = await reset(second!);
    expect(done.status).toBe(200);
    expect(done.headers.get(WAKE)).toBe('1');
    expect((await h.send('GET', '/get-session', { cookie: member.cookie })).body).toBeNull();
    expect((await h.signIn('member@example.test', PASSWORD)).status).toBe(401);
    expect((await refresh(h.handler, app)).status).toBe(400);
    expect((await reset(second!)).status).toBe(410);
    expect((await reset(first!)).status).toBe(404);
    expect((await reset(made.body.token)).status).toBe(404);
    // Nobody else's.
    expect((await h.send('GET', '/get-session', { cookie: owner.cookie })).body.user.id).toBe(owner.id);
    expect((await refresh(h.handler, others)).status).toBe(200);

    const [changed, ...more] = await jobs();
    expect(more).toEqual([]);
    expect(changed).toMatchObject({ stage: 'account-email', status: 'queued', payload: { kind: 'changed', user_id: member.id } });
    expect(changed!.payload.changed_at).toMatch(/^\d{4}-\d\d-\d\d \d\d:\d\d$/);
  });

  it('a new password under Account ends the links that were asked for', async () => {
    const token = await askedFor('member@example.test');
    const body = { currentPassword: PASSWORD, newPassword: NEW_PASSWORD };
    expect((await h.send('POST', '/change-password', { cookie: member.cookie, body })).status).toBe(200);
    expect((await reset(token, 'another fine password')).status).toBe(404);
  });

  it('does not work after an hour, or for somebody who was disabled meanwhile', async () => {
    const token = await askedFor('member@example.test');
    await h.pool.query("UPDATE invites SET expires_at = now() - interval '1 second' WHERE purpose = 'reset'");
    expect((await reset(token)).status).toBe(410);
    await h.pool.query("UPDATE invites SET expires_at = now() + interval '1 hour' WHERE purpose = 'reset'");
    await h.pool.query('UPDATE users SET banned = true WHERE id = $1', [member.id]);
    expect((await reset(token)).status).toBe(404);
  });

  it('sends one person three mails an hour, also when all are asked for at once', async () => {
    const replies = await Promise.all(Array.from({ length: 6 }, (_, i) => ask('member@example.test', { ip: `198.51.100.${i}` })));
    expect(replies.map((reply) => reply.status)).toEqual([200, 200, 200, 200, 200, 200]);
    expect(await jobs()).toHaveLength(6);
    const made = await tokens();
    expect(made).toHaveLength(3);
    for (const token of made) expect((await inspect(token)).status).toBe(200); // whoever has three has one that works

    // The hour counts from the first, however many follow.
    await h.pool.query("UPDATE rate_limits SET last_request = last_request - 3600 * 1000 WHERE key LIKE 'forgot-password|%'");
    await ask('member@example.test');
    expect(await tokens()).toHaveLength(4);
  });

  it('queues nothing before there is a library, and says the same', async () => {
    await h.pool.query('DELETE FROM libraries');
    const reply = await ask('member@example.test');
    expect([reply.status, reply.body]).toEqual([200, { status: true }]);
    expect(await jobs()).toEqual([]);
    const { rows } = await h.pool.query("SELECT 1 FROM invites WHERE purpose = 'reset'");
    expect(rows).toEqual([]); // no link without its mail
  });
});

describeDb('forgot password, the limits', { timeout: 60_000 }, () => {
  let h: DbHarness;
  beforeEach(async () => {
    h = await dbHarness({ OPENPHOTOS_MAIL: 'on', OPENPHOTOS_RATE_LIMIT_ENABLED: 'true' });
  });
  afterEach(() => h.close());

  it('ten an hour from one address, and an old counter of an account is left alone meanwhile', async () => {
    const ask = (email: string, ip = '198.51.100.7') => h.send('POST', '/forgot-password', { body: { email }, ip });
    const first = await ask('nobody@example.test');
    expect(first.headers.has(WAKE)).toBe(false); // only where the worker sleeps
    // 50 minutes ago. Better Auth deletes what is older than the longest window of its rules.
    await h.pool.query("UPDATE rate_limits SET last_request = last_request - 50 * 60 * 1000 WHERE key LIKE 'forgot-password|%'");
    const replies = await Promise.all(Array.from({ length: 9 }, (_, i) => ask(`somebody${i}@example.test`)));
    expect(replies.map((reply) => reply.status)).toEqual(Array(9).fill(200));
    const refused = await ask('owner@example.test');
    expect(refused.status).toBe(429);
    expect(refused.headers.has('x-retry-after')).toBe(true);
    expect((await ask('owner@example.test', '198.51.100.8')).status).toBe(200);

    // Its clean-up runs when a window of a rule is over.
    const other = () => h.send('POST', '/link/inspect', { body: { token: 'x'.repeat(43) }, ip: '198.51.100.9' });
    await other();
    await h.pool.query("UPDATE rate_limits SET last_request = last_request - 61 * 1000 WHERE key LIKE '%/link/inspect'");
    await other();
    await new Promise((resolve) => setTimeout(resolve, 300));
    const { rows } = await h.pool.query("SELECT count FROM rate_limits WHERE key LIKE 'forgot-password|%' ORDER BY last_request LIMIT 1");
    expect(rows).toEqual([{ count: 1 }]);
    const oldest = await h.pool.query("SELECT min(last_request) AS at FROM rate_limits WHERE key LIKE 'forgot-password|%'");
    expect(Date.now() - oldest.rows[0].at).toBeGreaterThan(49 * 60 * 1000);
  });

  it('is off without mail settings', async () => {
    const off = await dbHarness();
    try {
      const reply = await off.send('POST', '/forgot-password', { body: { email: 'owner@example.test' } });
      expect([reply.status, reply.body.code]).toEqual([409, 'MAIL_OFF']);
      expect((await off.send('GET', '/setup/status')).body.mail).toBe(false);
      expect((await h.send('GET', '/setup/status')).body.mail).toBe(true);
      const { rows } = await off.pool.query('SELECT 1 FROM rate_limits');
      expect(rows).toEqual([]);
    } finally {
      await off.close();
    }
  });
});
