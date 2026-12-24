// Checks the message catalogue against the code that uses it. Fails when:
//   - a key passed to t() in src/ is missing from src/i18n/locales/en.json and its parts (en.<part>.json),
//   - a key in en.json is not used anywhere in src/ (dead strings),
//   - an English message contains the phrase "end-to-end" (a wording rule from OP-008).
// A dynamic key such as t(`nav.${id}`) counts as using every key that starts with its literal prefix,
// and the prefix must match at least one key.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const catalogueDir = join(root, 'src', 'i18n', 'locales');
const srcDir = join(root, 'src');

// en.json, and the parts of it that load with a screen of their own (en.<part>.json).
const catalogues = readdirSync(catalogueDir)
  .filter((name) => /^en(\.[a-z]+)?\.json$/.test(name))
  .map((name) => JSON.parse(readFileSync(join(catalogueDir, name), 'utf8')));

/** Flattens nested objects into dotted keys, e.g. { nav: { photos: 'Photos' } } -> 'nav.photos'. */
function flatten(node, prefix = '', out = new Map()) {
  for (const [key, value] of Object.entries(node)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (typeof value === 'string') out.set(path, value);
    else flatten(value, path, out);
  }
  return out;
}

const messages = new Map(catalogues.flatMap((catalogue) => [...flatten(catalogue)]));

/** Source files that ship to users: components, pages, hooks and modules, excluding tests and the catalogue. */
function sourceFiles(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name === 'test' || name === 'locales') continue;
      sourceFiles(path, out);
    } else if (/\.(ts|tsx)$/.test(name) && !/\.test\.(ts|tsx)$/.test(name)) {
      out.push(path);
    }
  }
  return out;
}

const literalCall = /\bt\(\s*(['"])([^'"]+)\1/g;
const dynamicCall = /\bt\(\s*`([^`$]*)\$\{/g;

const used = new Map(); // key -> first place it is used
const problems = [];
const dynamicPrefixes = [];

for (const file of sourceFiles(srcDir)) {
  const text = readFileSync(file, 'utf8');
  const where = (index) => {
    const line = text.slice(0, index).split('\n').length;
    return `${relative(root, file).split(sep).join('/')}:${line}`;
  };
  for (const match of text.matchAll(literalCall)) {
    const key = match[2];
    if (!used.has(key)) used.set(key, where(match.index));
  }
  for (const match of text.matchAll(dynamicCall)) {
    dynamicPrefixes.push({ prefix: match[1], where: where(match.index) });
  }
}

for (const [key, place] of used) {
  if (!messages.has(key)) problems.push(`missing from en.json: "${key}" (used at ${place})`);
}

for (const { prefix, where: place } of dynamicPrefixes) {
  const matching = [...messages.keys()].filter((key) => key.startsWith(prefix));
  if (matching.length === 0) {
    problems.push(`dynamic key prefix "${prefix}" matches no keys in en.json (used at ${place})`);
  }
  for (const key of matching) used.set(key, place);
}

for (const key of messages.keys()) {
  if (!used.has(key)) problems.push(`unused in src/: "${key}" (defined in en.json)`);
}

for (const [key, value] of messages) {
  if (/end-to-end/i.test(value)) problems.push(`"${key}" contains the phrase "end-to-end"`);
  if (value.trim() === '') problems.push(`"${key}" is empty`);
}

if (problems.length > 0) {
  console.error('check-i18n: the message catalogue and the code disagree:');
  for (const problem of problems) console.error(`  - ${problem}`);
  process.exit(1);
}

console.log(`check-i18n: ${used.size} keys used in src/, all ${messages.size} keys in en.json are used and defined.`);
