// Random tokens for invite links, reset links and the first-run setup token.
//
// Tokens are 256 bits from the OS CSPRNG, base64url (43 characters). The database stores only
// SHA-256(token): the tokens are high-entropy, so a fast hash is enough to make a leaked table
// useless, and lookups stay indexable. The setup token is compared, not looked up, in constant
// time. Session tokens are Better Auth's own (see README "Session cookie contract").
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';

export const TOKEN_BYTES = 32;
const MIN_TOKEN_LENGTH = 16;
const MAX_TOKEN_LENGTH = 128;

export function newToken(): string {
  return randomBytes(TOKEN_BYTES).toString('base64url');
}

export function hashToken(token: string): Buffer {
  return createHash('sha256').update(token, 'utf8').digest();
}

/** Cheap shape check before any database work (also bounds the input size). */
export function plausibleToken(token: string): boolean {
  return token.length >= MIN_TOKEN_LENGTH && token.length <= MAX_TOKEN_LENGTH && /^[\x21-\x7e]+$/.test(token);
}

/** Constant-time comparison that does not leak the length of `expected`. */
export function tokensEqual(expected: string, given: string): boolean {
  return timingSafeEqual(hashToken(expected), hashToken(given));
}
