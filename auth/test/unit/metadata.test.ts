// The server answers for this service where an app looks for the way to sign in, because this
// service may be asleep (server: api/agents.py). What it says there has to be true here.
import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';
import { LOOK } from '../../src/connect.ts';
import { memoryHarness, request } from '../helpers.ts';
import { documents } from '../oauth.ts';

const said = JSON.parse(readFileSync(new URL('../../../server/tests/agents/authorization-server.json', import.meta.url), 'utf8')) as Record<string, unknown>;

it('is what the provider itself would say', async () => {
  const h = await memoryHarness({}, documents().fetchClient as never);
  const own = (await (h.auth.api as any).getOAuthServerConfig()) as Record<string, unknown>;
  const { scopes_supported: scopes, token_endpoint_auth_methods_supported: methods, ...rest } = said;
  expect(own).toMatchObject(rest);
  // Said more narrowly there: only permissions with tools, only apps without a secret.
  expect(own.scopes_supported).toEqual(expect.arrayContaining(scopes as string[]));
  expect(scopes).toContain(LOOK);
  expect(own.token_endpoint_auth_methods_supported).toEqual(expect.arrayContaining(methods as string[]));
});

it('is not answered here a second time', async () => {
  const h = await memoryHarness({}, documents().fetchClient as never);
  for (const path of ['/.well-known/oauth-authorization-server', '/.well-known/openid-configuration', '/jwks', '/token']) {
    expect((await h.handler(request('GET', path))).status).toBe(404);
  }
});
