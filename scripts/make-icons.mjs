// Draws the app icons from the brand mark (three petals, src/components/Sidebar.css `.brand-mark`) into public/.
// Run `node scripts/make-icons.mjs` after changing the mark; the results are committed.
import { writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { chromium } from '@playwright/test';

const out = (file) => fileURLToPath(new URL(`../public/${file}`, import.meta.url));

// The light palette of src/styles/tokens.css: accent, coral, focus, and paper behind them.
const PETALS = ['oklch(70% 0.14 170)', 'oklch(72% 0.13 35)', 'oklch(48% 0.16 260)'];
const PAPER = 'oklch(98% 0.012 95)';

// A 105 x 105 square with corners of 50 %, 50 %, 12 % and 50 %, turned about (84, 84) as in the CSS.
const PETAL = 'M52.5 0A52.5 52.5 0 0 1 105 52.5V92.4A12.6 12.6 0 0 1 92.4 105H52.5A52.5 52.5 0 0 1 0 52.5A52.5 52.5 0 0 1 52.5 0Z';

const browser = await chromium.launch();
const page = await browser.newPage();

const hex = (color) =>
  page.evaluate((value) => {
    const context = document.createElement('canvas').getContext('2d');
    context.fillStyle = value;
    context.fillRect(0, 0, 1, 1);
    return '#' + [...context.getImageData(0, 0, 1, 1).data.slice(0, 3)].map((n) => n.toString(16).padStart(2, '0')).join('');
  }, color);

const fills = [];
for (const color of PETALS) fills.push(await hex(color));
const paper = await hex(PAPER);
const petals = fills.map((fill, i) => `<path fill="${fill}" d="${PETAL}"${i ? ` transform="rotate(${i * 120} 84 84)"` : ''}/>`).join('');

await page.setContent(`<svg xmlns="http://www.w3.org/2000/svg"><g>${petals}</g></svg>`);
// The painted bounds (getBBox would give the bounds of the unturned squares): points along each outline.
const box = await page.evaluate(() => {
  const xs = [];
  const ys = [];
  for (const path of document.querySelectorAll('path')) {
    const matrix = path.transform.baseVal.consolidate()?.matrix ?? new DOMMatrix();
    const length = path.getTotalLength();
    for (let i = 0; i <= 720; i++) {
      const at = path.getPointAtLength((length * i) / 720);
      const point = new DOMPoint(at.x, at.y).matrixTransform(DOMMatrix.fromMatrix(matrix));
      xs.push(point.x);
      ys.push(point.y);
    }
  }
  return { x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys) };
});
const side = Math.ceil(Math.max(box.width, box.height));
const left = Math.round(box.x - (side - box.width) / 2);
const top = Math.round(box.y - (side - box.height) / 2);

writeFileSync(out('favicon.svg'), `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${left} ${top} ${side} ${side}">${petals}</svg>\n`);

/** One PNG: the mark at `share` of the width, on paper; `radius` rounds the paper (0: the whole square). */
async function png(file, size, share, radius) {
  const whole = side / share;
  const x = left - (whole - side) / 2;
  const y = top - (whole - side) / 2;
  await page.setViewportSize({ width: size, height: size });
  await page.setContent(
    `<style>body{margin:0}svg{display:block}</style><svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="${x} ${y} ${whole} ${whole}">` +
      `<rect x="${x}" y="${y}" width="${whole}" height="${whole}" rx="${whole * radius}" fill="${paper}"/>${petals}</svg>`,
  );
  await page.screenshot({ path: out(file), omitBackground: radius > 0 });
}

await png('icons/icon-192.png', 192, 0.72, 0.22);
await png('icons/icon-512.png', 512, 0.72, 0.22);
// Maskable: the launcher cuts its own shape; the mark stays inside the middle circle of 80 %.
await png('icons/icon-maskable-512.png', 512, 0.56, 0);
// iOS rounds the corners itself and shows transparency as black.
await png('icons/apple-touch-icon.png', 180, 0.66, 0);
await browser.close();
console.log(`icons written; paper ${paper}`);
