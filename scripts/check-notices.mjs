// Fails when a runtime dependency is not listed in THIRD_PARTY_NOTICES.md. Checks the web
// client (package.json), the auth service (auth/package.json) and the Python server
// (server/pyproject.toml), and that the written offer of source in server/docker/SOURCE-OFFER.txt
// (installed in the server image, OP-032) is reproduced verbatim in the notices. A package counts
// as listed when its name appears in backticks, as in the table rows (`react`).
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const MANIFESTS = ['package.json', 'auth/package.json'];

function readText(file) {
  try {
    return readFileSync(resolve(root, file), 'utf8');
  } catch (error) {
    console.error(`check-notices: cannot read ${file}: ${error.message}`);
    process.exit(1);
  }
}

const notices = readText('THIRD_PARTY_NOTICES.md');
let total = 0;
const missing = [];
for (const manifest of MANIFESTS) {
  const dependencies = Object.keys(JSON.parse(readText(manifest)).dependencies ?? {});
  total += dependencies.length;
  for (const name of dependencies) {
    if (!notices.includes(`\`${name}\``)) missing.push(`${name} (${manifest})`);
  }
}

// Python runtime dependencies: the quoted names in the `dependencies = [ ... ]` array.
const pyproject = readText('server/pyproject.toml');
const pyBlock = /^dependencies\s*=\s*\[([\s\S]*?)^\]/m.exec(pyproject);
if (!pyBlock) {
  console.error('check-notices: cannot find the dependencies array in server/pyproject.toml');
  process.exit(1);
}
const pyNames = [...pyBlock[1].replace(/#.*$/gm, '').matchAll(/"([A-Za-z0-9_.-]+)/g)].map((m) => m[1]);
total += pyNames.length;
for (const name of pyNames) {
  if (!notices.includes(`\`${name}\``)) missing.push(`${name} (server/pyproject.toml)`);
}

const normalise = (text) => text.replace(/\r\n/g, '\n').trim();
if (!normalise(notices).includes(normalise(readText('server/docker/SOURCE-OFFER.txt')))) {
  console.error('check-notices: server/docker/SOURCE-OFFER.txt is not reproduced verbatim in THIRD_PARTY_NOTICES.md');
  process.exit(1);
}

if (missing.length > 0) {
  console.error('check-notices: these runtime dependencies are missing from THIRD_PARTY_NOTICES.md:');
  for (const name of missing) {
    console.error(`  - ${name}`);
  }
  console.error('Add a row for each one (name, version range, license, homepage), then run: node scripts/check-notices.mjs');
  process.exit(1);
}

console.log(`check-notices: all ${total} runtime dependencies (${MANIFESTS.join(', ')}, server/pyproject.toml) are listed in THIRD_PARTY_NOTICES.md.`);
