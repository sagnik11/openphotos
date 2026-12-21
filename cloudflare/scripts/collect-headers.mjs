#!/usr/bin/env node
// Records what the Caddy proxy (deploy/web/Dockerfile, OPENPHOTOS_EDGE=direct) answers to the
// requests in test/parity/requests.json: status and every response header. The parity test
// (test/parity/parity.test.ts) replays the same requests against the Worker and compares.
//
//   node scripts/collect-headers.mjs https://localhost:8443 > caddy-headers.json
//
// Caddy serves "localhost" with a certificate from its own local CA, so certificate checks are
// off for this one base URL. Run by .github/workflows/cloudflare-worker.yml.
import { readFileSync } from 'node:fs';
import { request } from 'node:https';

const base = process.argv[2];
if (!base) {
  console.error('usage: node scripts/collect-headers.mjs <https base URL of the Caddy proxy>');
  process.exit(2);
}
const requests = JSON.parse(readFileSync(new URL('../test/parity/requests.json', import.meta.url), 'utf8'));

function get(path, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = request(new URL(path, base), { method: 'GET', headers, rejectUnauthorized: false, timeout: 15_000 }, (res) => {
      const chunks = [];
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString('utf8') }));
      res.on('error', reject);
    });
    req.on('timeout', () => req.destroy(new Error(`timeout: ${path}`)));
    req.on('error', reject);
    req.end();
  });
}

const index = await get('/');
const asset = /src="(\/assets\/[^"]+\.js)"/.exec(index.body)?.[1];
if (!asset) throw new Error('no /assets/*.js script in index.html');

const results = [];
for (const entry of requests) {
  const path = entry.path === '$ASSET' ? asset : entry.path;
  const response = await get(path, entry.headers);
  const headers = {};
  for (const [name, value] of Object.entries(response.headers)) {
    headers[name.toLowerCase()] = Array.isArray(value) ? value.join(', ') : String(value);
  }
  results.push({ path, requestHeaders: entry.headers ?? {}, status: response.status, headers });
}
process.stdout.write(`${JSON.stringify({ base, asset, results }, null, 2)}\n`);
