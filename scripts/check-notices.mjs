// Fails when a runtime dependency in package.json is not listed in THIRD_PARTY_NOTICES.md.
// A package counts as listed when its name appears in backticks, as in the table rows (`react`).
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

function readText(file) {
  try {
    return readFileSync(resolve(root, file), 'utf8');
  } catch (error) {
    console.error(`check-notices: cannot read ${file}: ${error.message}`);
    process.exit(1);
  }
}

const pkg = JSON.parse(readText('package.json'));
const notices = readText('THIRD_PARTY_NOTICES.md');
const dependencies = Object.keys(pkg.dependencies ?? {});

const missing = dependencies.filter((name) => !notices.includes(`\`${name}\``));

if (missing.length > 0) {
  console.error('check-notices: these runtime dependencies are missing from THIRD_PARTY_NOTICES.md:');
  for (const name of missing) {
    console.error(`  - ${name}`);
  }
  console.error('Add a row for each one (name, version range, license, homepage), then run: node scripts/check-notices.mjs');
  process.exit(1);
}

console.log(`check-notices: all ${dependencies.length} runtime dependencies are listed in THIRD_PARTY_NOTICES.md.`);
