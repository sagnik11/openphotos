// Tokens, client address, configuration, audit detail guard, database URL.
import { describe, expect, it } from 'vitest';
import { checkDetail } from '../../src/audit.ts';
import { resolveClientIp } from '../../src/client-ip.ts';
import { ConfigError, loadConfig } from '../../src/config.ts';
import { toLibpqUrl } from '../../src/db.ts';
import { isUuid, uuidv7 } from '../../src/ids.ts';
import { linkUrl } from '../../src/accounts.ts';
import { hashToken, newToken, plausibleToken, tokensEqual } from '../../src/tokens.ts';

describe('tokens', () => {
  it('are 256-bit base64url and unique', () => {
    const tokens = new Set(Array.from({ length: 100 }, newToken));
    expect(tokens.size).toBe(100);
    for (const token of tokens) expect(token).toMatch(/^[A-Za-z0-9_-]{43}$/);
  });

  it('are stored as SHA-256', () => {
    expect(hashToken('abc').toString('hex')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  });

  it('have a bounded shape', () => {
    expect(plausibleToken(newToken())).toBe(true);
    expect(plausibleToken('short')).toBe(false);
    expect(plausibleToken('x'.repeat(129))).toBe(false);
    expect(plausibleToken('has space in it 1234')).toBe(false);
    expect(plausibleToken('ünïcödé-token-12345')).toBe(false);
  });

  it('compare in constant time', () => {
    expect(tokensEqual('same-token-value', 'same-token-value')).toBe(true);
    expect(tokensEqual('same-token-value', 'same-token-valuf')).toBe(false);
    expect(tokensEqual('same-token-value', '')).toBe(false);
  });

  it('go in the link fragment', () => {
    expect(linkUrl('https://p.example.test', 'invite', 'tok')).toBe('https://p.example.test/invite#tok');
    expect(linkUrl('https://p.example.test', 'reset', 'tok')).toBe('https://p.example.test/reset#tok');
  });
});

describe('ids', () => {
  it('are UUIDv7, ordered by time', () => {
    const first = uuidv7(1_700_000_000_000);
    const second = uuidv7(1_700_000_000_001);
    expect(isUuid(first)).toBe(true);
    expect(first[14]).toBe('7');
    expect(first < second).toBe(true);
  });
});

describe('client address', () => {
  const trusted = ['127.0.0.1'];

  it('is the socket address when the peer is not a trusted proxy', () => {
    expect(resolveClientIp('203.0.113.5', '198.51.100.1', trusted)).toBe('203.0.113.5');
  });

  it('comes from X-Forwarded-For only through a trusted proxy', () => {
    expect(resolveClientIp('127.0.0.1', '198.51.100.1', trusted)).toBe('198.51.100.1');
    expect(resolveClientIp('::ffff:127.0.0.1', '198.51.100.1', trusted)).toBe('198.51.100.1');
  });

  it('takes the rightmost untrusted hop, so a client cannot prepend its own', () => {
    expect(resolveClientIp('127.0.0.1', '1.2.3.4, 198.51.100.1', trusted)).toBe('198.51.100.1');
    expect(resolveClientIp('127.0.0.1', '198.51.100.1, 127.0.0.1', trusted)).toBe('198.51.100.1');
  });

  it('falls back to the peer on garbage', () => {
    expect(resolveClientIp('127.0.0.1', 'not-an-ip', trusted)).toBe('127.0.0.1');
    expect(resolveClientIp(undefined, undefined, trusted)).toBe('unknown');
  });
});

describe('configuration', () => {
  const base = { BETTER_AUTH_SECRET: 's'.repeat(40) };

  it('has development defaults', () => {
    const config = loadConfig(base);
    expect(config).toMatchObject({
      environment: 'development',
      publicUrl: 'http://localhost:5173',
      cookieSecure: true,
      port: 8081,
      sessionIdleDays: 30,
      sessionMaxDays: 90,
      elevatedSessionHours: 12,
      setupTokenRequired: true,
      forwardedAllowIps: ['127.0.0.1'],
      rateLimitEnabled: true,
    });
  });

  it.each([
    [{}, /BETTER_AUTH_SECRET is required/],
    [{ BETTER_AUTH_SECRET: 'short' }, /at least 32/],
    [{ BETTER_AUTH_SECRET: 'better-auth-secret-12345678901234567890' }, /at least 32/],
    [{ ...base, OPENPHOTOS_ENVIRONMENT: 'staging' }, /OPENPHOTOS_ENVIRONMENT/],
    [{ ...base, OPENPHOTOS_ENVIRONMENT: 'production' }, /OPENPHOTOS_PUBLIC_URL is required/],
    [{ ...base, OPENPHOTOS_ENVIRONMENT: 'production', OPENPHOTOS_PUBLIC_URL: 'http://p.example.test' }, /https/],
    [{ ...base, OPENPHOTOS_ENVIRONMENT: 'production', OPENPHOTOS_PUBLIC_URL: 'https://p.example.test', OPENPHOTOS_COOKIE_SECURE: 'false' }, /COOKIE_SECURE/],
    [{ ...base, OPENPHOTOS_PUBLIC_URL: 'https://p.example.test/photos' }, /without a path/],
    [{ ...base, OPENPHOTOS_PUBLIC_URL: 'p.example.test' }, /absolute URL/],
    [{ ...base, OPENPHOTOS_SETUP_TOKEN: 'short' }, /SETUP_TOKEN/],
    [{ ...base, OPENPHOTOS_COOKIE_SECURE: 'maybe' }, /true or false/],
    [{ ...base, OPENPHOTOS_SESSION_MAX_DAYS: '0' }, /SESSION_MAX_DAYS/],
  ])('refuses %o', (env, message) => {
    expect(() => loadConfig(env as Record<string, string>)).toThrow(ConfigError);
    expect(() => loadConfig(env as Record<string, string>)).toThrow(message);
  });

  it('normalizes origins', () => {
    const config = loadConfig({ ...base, OPENPHOTOS_PUBLIC_URL: 'https://P.example.test/', OPENPHOTOS_TRUSTED_ORIGINS: 'http://localhost:5173, https://b.example.test' });
    expect(config.publicUrl).toBe('https://p.example.test');
    expect(config.trustedOrigins).toEqual(['http://localhost:5173', 'https://b.example.test']);
  });
});

describe('audit detail', () => {
  it.each(['password', 'newPassword', 'token', 'token_hash', 'email', 'cookie', 'publicKey', 'credentialID'])('refuses %s', (key) => {
    expect(() => checkDetail({ [key]: 'x' })).toThrow(/audit detail/);
  });

  it('allows ordinary keys', () => {
    expect(() => checkDetail({ ip: '203.0.113.1', reason: 'invalid_credentials', role: 'member' })).not.toThrow();
  });
});

describe('database URL', () => {
  it('accepts the SQLAlchemy form the server uses', () => {
    expect(toLibpqUrl('postgresql+psycopg://u:p@h:5432/d')).toBe('postgresql://u:p@h:5432/d');
    expect(toLibpqUrl('postgresql://u:p@h/d')).toBe('postgresql://u:p@h/d');
  });
});
