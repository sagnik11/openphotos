// Fails when the Content-Security-Policy in the production proxy (deploy/Caddyfile), the Cloudflare
// edge Worker (cloudflare/src/policy.ts), the `vite preview` header (vite.config.ts) and the <meta>
// tag in index.html drift apart. The Caddyfile, the Worker and vite.config.ts must be identical; the
// meta tag is the same policy without frame-ancestors, which browsers ignore in a <meta> tag.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const read = (file) => readFileSync(resolve(root, file), 'utf8');

function fail(message) {
  console.error(`check-csp: ${message}`);
  process.exit(1);
}

function directives(policy) {
  return policy
    .split(';')
    .map((part) => part.trim().replace(/\s+/g, ' '))
    .filter(Boolean);
}

const viteSource = read('vite.config.ts');
const viteBlock = viteSource.match(/const contentSecurityPolicy = \[([\s\S]*?)\]\.join\('; '\)/);
if (!viteBlock) fail('cannot find `const contentSecurityPolicy = [...].join(\'; \')` in vite.config.ts');
const vite = [...viteBlock[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);

const caddyMatch = read('deploy/Caddyfile').match(/^\s*\??Content-Security-Policy "([^"]+)"\s*$/m);
if (!caddyMatch) fail('cannot find the Content-Security-Policy header in deploy/Caddyfile');
const caddy = directives(caddyMatch[1]);

const workerMatch = read('cloudflare/src/policy.ts').match(/CONTENT_SECURITY_POLICY =\s*"([^"]+)";/);
if (!workerMatch) fail('cannot find CONTENT_SECURITY_POLICY in cloudflare/src/policy.ts');
const worker = directives(workerMatch[1]);

const metaMatch =read('index.html').match(/<meta http-equiv="Content-Security-Policy" content="([^"]+)"/);
if (!metaMatch) fail('cannot find the Content-Security-Policy <meta> tag in index.html');
const meta = directives(metaMatch[1]);

const same = (a, b) => a.length === b.length && a.every((value, i) => value === b[i]);
if (!vite.includes("frame-ancestors 'none'")) fail("vite.config.ts policy lacks frame-ancestors 'none'");
if (!same(caddy, vite)) {
  fail(`deploy/Caddyfile and vite.config.ts differ:\n  Caddyfile: ${caddy.join('; ')}\n  vite:      ${vite.join('; ')}`);
}
if (!same(worker, vite)) {
  fail(`cloudflare/src/policy.ts and vite.config.ts differ:\n  Worker: ${worker.join('; ')}\n  vite:   ${vite.join('; ')}`);
}
const withoutFrameAncestors =vite.filter((d) => !d.startsWith('frame-ancestors'));
if (!same(meta, withoutFrameAncestors)) {
  fail(`index.html <meta> differs from vite.config.ts minus frame-ancestors:\n  meta: ${meta.join('; ')}\n  want: ${withoutFrameAncestors.join('; ')}`);
}
console.log(`check-csp: deploy/Caddyfile, cloudflare/src/policy.ts, vite.config.ts and index.html agree (${vite.length} directives).`);
