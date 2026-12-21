// Removes from node_modules every installed package that the service cannot load at run time.
//
// Why: `npm ci --omit=dev` keeps packages that are dev dependencies *and* optional peers of a
// runtime dependency (npm marks them `devOptional`). Vitest is an optional peer of better-auth, so
// a plain production install still carries Vitest, Vite, Rolldown, LightningCSS and their
// dependencies, none of which the service imports. Omitting optional dependencies as well
// (`--omit=optional`) would also drop the prebuilt @node-rs/argon2 binaries, which are ordinary
// optional dependencies, so that is not an option.
//
// What: starting from the root package's `dependencies`, follow every installed package's
// `dependencies`, `optionalDependencies` and required (non-optional) `peerDependencies`, using
// the paths recorded in package-lock.json and Node's resolution order. Whatever is installed but
// not reached is deleted. Optional peers are not followed: a runtime package that wants one
// checks for it itself (better-auth only loads Vitest from its test utilities).
//
// Usage (auth/Dockerfile): npm ci --omit=dev --ignore-scripts && node scripts/prune-production.mjs
// Exits non-zero if a package it must keep is missing.
import { existsSync, readdirSync, readFileSync, rmSync, lstatSync, readlinkSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

const root = process.cwd();
const lock = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8'));
const packages = lock.packages ?? {};

/** The lock path a dependency `name` of the package at `from` resolves to, or undefined. */
function resolveFrom(from, name) {
  let base = from;
  for (;;) {
    const candidate = base ? `${base}/node_modules/${name}` : `node_modules/${name}`;
    if (packages[candidate] && existsSync(join(root, candidate))) return candidate;
    if (!base) return undefined;
    const cut = base.lastIndexOf('/node_modules/');
    base = cut === -1 ? '' : base.slice(0, cut);
  }
}

const keep = new Set();
const missing = [];
const queue = [];

function visit(from, name, required) {
  const target = resolveFrom(from, name);
  if (!target) {
    if (required) missing.push(`${name} (needed by ${from || 'the root package'})`);
    return;
  }
  if (keep.has(target)) return;
  keep.add(target);
  queue.push(target);
}

for (const name of Object.keys(packages['']?.dependencies ?? {})) visit('', name, true);
while (queue.length > 0) {
  const path = queue.shift();
  const meta = packages[path];
  for (const name of Object.keys(meta.dependencies ?? {})) visit(path, name, true);
  // Platform packages (for example @node-rs/argon2-linux-x64-gnu): only the matching one is installed.
  for (const name of Object.keys(meta.optionalDependencies ?? {})) visit(path, name, false);
  const optionalPeers = meta.peerDependenciesMeta ?? {};
  for (const name of Object.keys(meta.peerDependencies ?? {})) {
    if (!optionalPeers[name]?.optional) visit(path, name, true);
  }
}

if (missing.length > 0) {
  console.error('prune-production: required packages are not installed:');
  for (const item of missing) console.error(`  - ${item}`);
  process.exit(1);
}

let removed = 0;
// Deepest paths first, so a nested package is not visited after its parent directory is gone.
const installed = Object.keys(packages)
  .filter((path) => path.startsWith('node_modules/') && !packages[path].link)
  .sort((a, b) => b.length - a.length);
for (const path of installed) {
  if (keep.has(path)) continue;
  const dir = join(root, path);
  if (!existsSync(dir)) continue;
  rmSync(dir, { recursive: true, force: true });
  removed += 1;
}

// Drop dangling links in node_modules/.bin (vitest, vite, ...).
const bin = join(root, 'node_modules', '.bin');
if (existsSync(bin)) {
  for (const entry of readdirSync(bin)) {
    const link = join(bin, entry);
    if (lstatSync(link).isSymbolicLink() && !existsSync(resolve(dirname(link), readlinkSync(link)))) {
      rmSync(link, { force: true });
    }
  }
}

console.log(`prune-production: kept ${keep.size} packages, removed ${removed}.`);
