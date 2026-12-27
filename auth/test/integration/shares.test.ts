// Album sharing (SHR-5): the server writes a pending share plus a member invite in the shared
// database (server/src/openphotos/sharing/invites.py); accepting that invite with the same email
// attaches every pending share for the email to the new account. The rows are written here exactly
// as the server writes them, which pins the cross-service contract.
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { PASSWORD, PUBLIC_URL } from '../helpers.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

describeDb('pending album shares', () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };
  let libraryId: string;

  beforeEach(async () => {
    h = await dbHarness();
    owner = await h.setup();
    libraryId = randomUUID();
    await h.pool.query(`INSERT INTO libraries (id, owner_id, name, key_version) VALUES ($1, $2, 'Olive''s library', 1)`, [libraryId, owner.id]);
  });
  afterEach(async () => {
    await h.close();
  });

  async function album(name: string): Promise<string> {
    const id = randomUUID();
    await h.pool.query('INSERT INTO albums (id, library_id, name, created_by) VALUES ($1, $2, $3, $4)', [id, libraryId, name, owner.id]);
    return id;
  }

  /** What the server does for a share with an unknown email: an invite plus a pending share. */
  async function shareWithInvite(albumId: string, email: string): Promise<{ token: string; inviteId: string; shareId: string }> {
    const token = randomBytes(32).toString('base64url');
    const inviteId = randomUUID();
    await h.pool.query(
      `INSERT INTO invites (id, token_hash, created_by, role, purpose, created_at, expires_at)
       VALUES ($1, $2, $3, 'member', 'invite', now(), now() + interval '7 days')`,
      [inviteId, createHash('sha256').update(token, 'utf8').digest(), owner.id],
    );
    const shareId = randomUUID();
    await h.pool.query(
      `INSERT INTO album_shares (id, album_id, library_id, email, role, invite_id, created_by)
       VALUES ($1, $2, $3, $4, 'viewer', $5, $6)`,
      [shareId, albumId, libraryId, email, inviteId, owner.id],
    );
    return { token, inviteId, shareId };
  }

  const accept = (token: string, email: string) =>
    h.send('POST', '/invite/accept', {
      body: { token, email, name: 'Maya', password: PASSWORD, acknowledgeOperatorAccess: true },
    });

  it('the server-made link is a normal invite link that shows nothing of the album', async () => {
    const { token } = await shareWithInvite(await album('Goa Secret Trip'), 'maya@example.test');
    const inspected = await h.send('POST', '/link/inspect', { body: { token } });
    expect(inspected.status).toBe(200);
    const inviterName = (await h.pool.query('SELECT display_name FROM users WHERE id = $1', [owner.id])).rows[0].display_name;
    expect(typeof inviterName).toBe('string');
    // Everyone needs an account: the link only creates one. No title, cover or album id here.
    expect(inspected.body).toEqual({ purpose: 'invite', role: 'member', expiresAt: expect.any(String), email: null, name: null, invitedBy: inviterName, sees: 'shared', locations: false });
    expect(JSON.stringify(inspected.body)).not.toMatch(/Goa|album/i);
    expect(`${PUBLIC_URL}/invite#${token}`).toMatch(/\/invite#[A-Za-z0-9_-]{43}$/);
  });

  it('accepting with the same email attaches every pending share for it', async () => {
    const first = await shareWithInvite(await album('Goa'), 'maya@example.test');
    const second = await shareWithInvite(await album('Rome'), 'maya@example.test');
    const otherPerson = await shareWithInvite(await album('Oslo'), 'someone@example.test');

    const reply = await accept(first.token, 'Maya@Example.test');
    expect(reply.status).toBe(201);
    const userId = reply.body.user.id;
    const shares = await h.pool.query('SELECT id, user_id, accepted_at, invite_id FROM album_shares ORDER BY created_at');
    const byId = new Map(shares.rows.map((row) => [row.id, row]));
    for (const id of [first.shareId, second.shareId]) {
      expect(byId.get(id)).toMatchObject({ user_id: userId, invite_id: null });
      expect(byId.get(id).accepted_at).toBeTruthy();
    }
    expect(byId.get(otherPerson.shareId)).toMatchObject({ user_id: null, invite_id: otherPerson.inviteId });
    // The second share's invite is now pointless and was deleted; the other person's stays.
    const invites = await h.pool.query('SELECT id FROM invites WHERE used_at IS NULL');
    expect(invites.rows.map((row) => row.id)).toEqual([otherPerson.inviteId]);
    const [entry] = await h.audits('invite.accept');
    expect(entry).toMatchObject({ detail: { album_shares_attached: 2 } });
  });

  it('a different email attaches nothing', async () => {
    const share = await shareWithInvite(await album('Goa'), 'maya@example.test');
    const reply = await accept(share.token, 'not-maya@example.test');
    expect(reply.status).toBe(201);
    const row = (await h.pool.query('SELECT user_id FROM album_shares WHERE id = $1', [share.shareId])).rows[0];
    expect(row.user_id).toBeNull();
  });

  it("an invite made for one person's share cannot claim another person's shares", async () => {
    const mine = await shareWithInvite(await album('Goa'), 'mallory@example.test');
    const victims = await shareWithInvite(await album('Rome'), 'maya@example.test');
    const reply = await accept(mine.token, 'maya@example.test');
    expect(reply.status).toBe(201);
    const rows = await h.pool.query('SELECT id, user_id FROM album_shares');
    for (const row of rows.rows) expect(row.user_id).toBeNull();
    const invite = await h.pool.query('SELECT used_at FROM invites WHERE id = $1', [victims.inviteId]);
    expect(invite.rows[0].used_at).toBeNull();
  });

  it('an invite that is not for a share does not claim pending shares', async () => {
    const share = await shareWithInvite(await album('Goa'), 'maya@example.test');
    const created = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const reply = await accept(created.body.token, 'maya@example.test');
    expect(reply.status).toBe(201);
    const row = (await h.pool.query('SELECT user_id FROM album_shares WHERE id = $1', [share.shareId])).rows[0];
    expect(row.user_id).toBeNull();
  });

  it('an album invite makes an account that sees only albums, whatever the request asks for', async () => {
    const share = await shareWithInvite(await album('Goa'), 'maya@example.test');
    await h.send('POST', '/invite/accept', {
      body: {
        token: share.token,
        email: 'maya@example.test',
        name: 'Maya',
        password: PASSWORD,
        acknowledgeOperatorAccess: true,
        libraryAccess: 'all',
        library_access: 'all',
        sees: 'everyone',
        role: 'admin',
      },
    });
    // Refused for what it does not know, or accepted without it: then this one finds the link used.
    await accept(share.token, 'maya@example.test');
    const people = await h.pool.query('SELECT email, role, library_access FROM users WHERE id <> $1', [owner.id]);
    expect(people.rows).toEqual([{ email: 'maya@example.test', role: 'member', library_access: 'albums' }]);
  });
});
