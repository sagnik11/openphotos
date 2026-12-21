// The client address used for rate limiting, session rows and audit entries.
//
// Better Auth reads the address from request headers only. The HTTP server therefore resolves
// it once, from the socket and (only when the socket peer is a trusted proxy) X-Forwarded-For,
// and writes it into CLIENT_IP_HEADER, overwriting anything the client sent. This mirrors
// uvicorn's `forwarded_allow_ips` in the Python server: with the default (127.0.0.1) a client
// cannot pick its own address by sending X-Forwarded-For.
import { isIP } from 'node:net';
import type { IncomingMessage } from 'node:http';

export const CLIENT_IP_HEADER = 'x-openphotos-client-ip';

function normalize(address: string): string {
  const trimmed = address.trim();
  return trimmed.toLowerCase().startsWith('::ffff:') && isIP(trimmed.slice(7)) === 4 ? trimmed.slice(7) : trimmed;
}

function isTrusted(address: string, trusted: readonly string[]): boolean {
  return trusted.includes('*') || trusted.includes(address);
}

/**
 * Walks X-Forwarded-For from the right, skipping trusted proxies, and returns the first address
 * that is not one. Falls back to the socket address.
 */
export function resolveClientIp(socketAddress: string | undefined, forwardedFor: string | string[] | undefined, trusted: readonly string[]): string {
  const peer = normalize(socketAddress ?? '');
  if (!peer || !isTrusted(peer, trusted) || forwardedFor === undefined) return peer || 'unknown';
  const hops = (Array.isArray(forwardedFor) ? forwardedFor.join(',') : forwardedFor)
    .split(',')
    .map(normalize)
    .filter(Boolean);
  for (let i = hops.length - 1; i >= 0; i--) {
    const hop = hops[i]!;
    if (isIP(hop) === 0) return peer;
    if (!isTrusted(hop, trusted)) return hop;
  }
  return hops[0] ?? peer;
}

export function setClientIpHeader(req: IncomingMessage, trusted: readonly string[]): void {
  req.headers[CLIENT_IP_HEADER] = resolveClientIp(req.socket.remoteAddress, req.headers['x-forwarded-for'], trusted);
}

export function clientIp(headers: Headers | undefined | null): string | undefined {
  return headers?.get(CLIENT_IP_HEADER) ?? undefined;
}
