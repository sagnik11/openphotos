// What the edge enforces: the security headers, cache headers and request body limits of
// deploy/Caddyfile, ported value for value. Change both files together: scripts/check-csp.mjs
// compares the CSP, and the parity test (test/parity/, .github/workflows/cloudflare-worker.yml)
// runs Caddy and this Worker side by side and compares every header below.

/**
 * Identical to contentSecurityPolicy in vite.config.ts and to the Caddyfile. index.html carries the
 * same policy minus frame-ancestors as a <meta> tag. scripts/check-csp.mjs fails CI if they drift.
 */
export const CONTENT_SECURITY_POLICY =
  "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; connect-src 'self'; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'";

/**
 * Written on every response, replacing whatever the upstream sent (plain fields in the Caddyfile's
 * `header` block).
 */
export const ENFORCED_HEADERS: Readonly<Record<string, string>> = {
  // Two years. No `preload`: see the Caddyfile for why.
  'strict-transport-security': 'max-age=63072000; includeSubDomains',
  'x-frame-options': 'DENY',
  // Camera, microphone and location off; WebAuthn (passkeys) allowed for this origin only.
  'permissions-policy':
    'camera=(), microphone=(), geolocation=(), payment=(), usb=(), publickey-credentials-get=(self), publickey-credentials-create=(self)',
  'cross-origin-opener-policy': 'same-origin',
};

/**
 * Defaults, written only when the upstream sent none (`?` fields in the Caddyfile), so the stricter
 * per-response values of the media endpoint (`default-src 'none'; sandbox`, `no-referrer`) are kept.
 */
export const DEFAULT_HEADERS: Readonly<Record<string, string>> = {
  'content-security-policy': CONTENT_SECURITY_POLICY,
  'x-content-type-options': 'nosniff',
  // Not no-referrer: browsers would then send `Origin: null` on same-origin fetch() POSTs and the
  // auth service's trusted-origin check would refuse every sign-in (see the Caddyfile).
  'referrer-policy': 'strict-origin-when-cross-origin',
  'cross-origin-resource-policy': 'same-origin',
};

/** Removed from every response (`-Server` in the Caddyfile). */
export const REMOVED_RESPONSE_HEADERS: readonly string[] = ['server'];

/**
 * On a response of the api or the auth service: the request queued a job, so the worker container has
 * to run (server/src/openphotos/jobs/wake.py, auth/src/forgot.ts). For this Worker only; it is removed
 * from the response. They send it only here (OPENPHOTOS_WORKER_SLEEP), so Caddy has nothing to remove.
 */
export const WAKE_HEADER = 'x-openphotos-wake-worker';

/**
 * On the health responses only: the version id of the edge that answered, and of the Durable Object
 * in front of the service. An object answers for its container only once that runs the object's own
 * image and settings, so equal ids prove that the deployed version runs (scripts/smoke.mjs).
 */
export const VERSION_HEADER = 'x-openphotos-version';
export const SERVICE_VERSION_HEADER = 'x-openphotos-service-version';
export const HEALTH_PATHS: ReadonlySet<string> = new Set(['/api/health', '/api/auth/health', '/api/health/worker']);

/** Every header name the parity test compares with Caddy. */
export const SECURITY_HEADER_NAMES: readonly string[] = [
  ...Object.keys(ENFORCED_HEADERS),
  ...Object.keys(DEFAULT_HEADERS),
  ...REMOVED_RESPONSE_HEADERS,
];

/** Hashed build assets never change; everything else of the web client is revalidated. */
export const CACHE_HASHED_ASSET = 'public, max-age=31536000, immutable';
export const CACHE_REVALIDATE = 'no-cache';

const MiB = 1024 * 1024;

/** Request body limits (`request_body max_size` in the Caddyfile). */
export const BODY_LIMITS = {
  /** /api/auth/*, /api/events and the rest of /api/*. */
  default: 1 * MiB,
  /**
   * PUT /api/uploads/{id}/parts/{n} and /api/uploads/file: 8 MiB parts by default (OPENPHOTOS_UPLOAD_PART_SIZE_BYTES),
   * with headroom. The server rejects anything larger than the part size itself.
   */
  uploadPart: 16 * MiB,
} as const;

/**
 * Request headers a client must not be able to set: the client address and scheme are the edge's
 * to state (X-Forwarded-For and X-Real-IP come from CF-Connecting-IP only), hop-by-hop headers
 * end at the edge (RFC 9110 section 7.6.1, as Caddy's reverse_proxy does), and
 * cf-container-target-port selects the container port in @cloudflare/containers' Container.fetch.
 * src/containers.ts does not read it, but a client has no business sending it either.
 */
export const DROPPED_REQUEST_HEADERS: readonly string[] = [
  // Client address and scheme, in every spelling a server might trust.
  'forwarded',
  'x-forwarded-for',
  'x-forwarded-host',
  'x-forwarded-proto',
  'x-forwarded-port',
  'x-forwarded-scheme',
  'x-forwarded-ssl',
  'x-real-ip',
  'x-client-ip',
  'x-cluster-client-ip',
  'true-client-ip',
  'cf-connecting-ip',
  'cf-connecting-ipv6',
  // Written by the auth service itself from the trusted address (auth/src/client-ip.ts).
  'x-openphotos-client-ip',
  // Hop-by-hop.
  'connection',
  'keep-alive',
  'proxy-connection',
  'proxy-authorization',
  'proxy-authenticate',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade',
  // Container port selection (see above).
  'cf-container-target-port',
];
