import { describe, expect, it } from 'vitest';
import { BODY_LIMITS } from '../src/policy';
import { classify } from '../src/routing';

describe('classify (the routes of deploy/Caddyfile)', () => {
  it.each([
    ['GET', '/api/auth/get-session', 'auth'],
    ['POST', '/api/auth/sign-in/email', 'auth'],
    ['GET', '/api/auth/health', 'auth'],
    // `/api/auth/*` does not match /api/auth itself in Caddy either: it goes to the API.
    ['GET', '/api/auth', 'api'],
    ['GET', '/api/authx/y', 'api'],
    ['GET', '/api/health', 'api'],
    ['GET', '/api/events', 'api'],
    ['GET', '/api/maps/world.pmtiles', 'api'],
    ['GET', '/api/internal/anything', 'internal'],
    ['GET', '/api/internal', 'internal'],
    ['GET', '/api/health/worker', 'worker-health'],
    ['GET', '/', 'static'],
    ['GET', '/settings/keys', 'static'],
    ['GET', '/assets/index-abc.js', 'static'],
    // Connected apps: the endpoint and the documents for the sign-in.
    ['POST', '/mcp', 'api'],
    ['GET', '/mcp', 'api'],
    ['GET', '/.well-known/oauth-protected-resource', 'api'],
    ['GET', '/.well-known/oauth-protected-resource/mcp', 'api'],
    ['GET', '/.well-known/oauth-authorization-server/api/auth', 'api'],
    ['GET', '/.well-known/openid-configuration/api/auth', 'api'],
    ['GET', '/mcp/', 'static'],
    ['GET', '/mcpx', 'static'],
    ['GET', '/connect', 'static'],
    ['GET', '/.well-known/security.txt', 'static'],
    // Not under /api/: the web client (SPA fallback), as with Caddy.
    ['GET', '/api', 'static'],
  ])('%s %s goes to %s', (method, path, kind) => {
    expect(classify(method, path).kind).toBe(kind);
  });

  it('matches like Caddy: percent-decoded and case-insensitive', () => {
    expect(classify('GET', '/API/Internal/x').kind).toBe('internal');
    expect(classify('GET', '/api/%69nternal/x').kind).toBe('internal');
    expect(classify('GET', '/api/%41uth/session').kind).toBe('auth');
    expect(classify('GET', '/ASSETS/x.js')).toEqual({ kind: 'static', hashedAsset: true });
  });

  it('refuses malformed percent-encoding', () => {
    expect(classify('GET', '/api/%E0%A4%A').kind).toBe('bad-request');
  });

  it('gives upload parts 16 MiB and everything else 1 MiB', () => {
    expect(classify('PUT', '/api/uploads/u1/parts/3')).toMatchObject({ kind: 'api', bodyLimit: BODY_LIMITS.uploadPart });
    expect(classify('PUT', '/api/uploads/file')).toMatchObject({ kind: 'api', bodyLimit: BODY_LIMITS.uploadPart });
    expect(classify('PUT', '/api/uploads/file/x')).toMatchObject({ bodyLimit: BODY_LIMITS.default });
    expect(classify('POST', '/api/uploads/u1/parts/3')).toMatchObject({ bodyLimit: BODY_LIMITS.default });
    expect(classify('PUT', '/api/uploads/u1/parts/x')).toMatchObject({ bodyLimit: BODY_LIMITS.default });
    expect(classify('PUT', '/api/uploads/u1/parts/3/x')).toMatchObject({ bodyLimit: BODY_LIMITS.default });
    expect(classify('POST', '/api/auth/sign-in/email')).toMatchObject({ bodyLimit: BODY_LIMITS.default });
    expect(BODY_LIMITS).toEqual({ default: 1024 * 1024, uploadPart: 16 * 1024 * 1024 });
  });

  it('marks the streams that must not be transformed', () => {
    expect(classify('GET', '/api/events')).toMatchObject({ stream: 'events' });
    expect(classify('GET', '/api/events/x')).toMatchObject({ stream: 'events' });
    expect(classify('GET', '/api/maps/world.pmtiles')).toMatchObject({ stream: 'pmtiles' });
    expect(classify('HEAD', '/api/maps/eu-2026.pmtiles')).toMatchObject({ stream: 'pmtiles' });
    expect(classify('GET', '/api/maps/style.json')).toMatchObject({ stream: 'default' });
    // ZIP archives need no rule of their own: `default` passes the body on as it comes.
    expect(classify('GET', '/api/downloads/token')).toMatchObject({ stream: 'default' });
    expect(classify('GET', '/api/exports/token')).toMatchObject({ kind: 'api', stream: 'default' });
  });
});
