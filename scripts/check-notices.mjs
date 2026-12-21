// Fails when a runtime dependency is not listed in THIRD_PARTY_NOTICES.md. Checks the web
// client (package.json) and the auth service (auth/package.json). A package counts as listed
// when its name appears in backticks, as in the table rows (`react`).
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

if (missing.length > 0) {
  console.error('check-notices: these runtime dependencies are missing from THIRD_PARTY_NOTICES.md:');
  for (const name of missing) {
    console.error(`  - ${name}`);
  }
  console.error('Add a row for each one (name, version range, license, homepage), then run: node scripts/check-notices.mjs');
  process.exit(1);
}

console.log(`check-notices: all ${total} runtime dependencies (${MANIFESTS.join(', ')}) are listed in THIRD_PARTY_NOTICES.md.`);
