import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

// Contrast checks run against the real token values in tokens.css, so a palette edit cannot silently
// break readability. WCAG 2.2: 4.5:1 for text, 3:1 for focus rings and other UI boundaries.

const css = readFileSync(resolve(process.cwd(), 'src/styles/tokens.css'), 'utf8')

function block(selector: string): string {
  const start = css.indexOf(`${selector} {`)
  expect(start, `${selector} block`).toBeGreaterThanOrEqual(0)
  return css.slice(start, css.indexOf('\n}', start))
}

function colors(selector: string): Record<string, [number, number, number]> {
  const out: Record<string, [number, number, number]> = {}
  for (const m of block(selector).matchAll(/--color-([a-z0-9-]+):\s*oklch\(([\d.]+)%\s+([\d.]+)\s+([\d.]+)\)/g)) {
    out[m[1]] = [Number(m[2]) / 100, Number(m[3]), Number(m[4])]
  }
  return out
}

/** OKLCH to linear sRGB (Björn Ottosson's matrices), clipped to the gamut. */
function linear([l, c, h]: [number, number, number]): [number, number, number] {
  const a = c * Math.cos((h * Math.PI) / 180)
  const b = c * Math.sin((h * Math.PI) / 180)
  const l_ = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m_ = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s_ = (l - 0.0894841775 * a - 1.291485548 * b) ** 3
  const clip = (v: number) => Math.min(1, Math.max(0, v))
  return [
    clip(4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_),
    clip(-1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_),
    clip(-0.0041960863 * l_ - 0.7034186147 * m_ + 1.707614701 * s_),
  ]
}

function luminance(color: [number, number, number]): number {
  const [r, g, b] = linear(color)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrast(a: [number, number, number], b: [number, number, number]): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

const textPairs: Array<[string, string]> = [
  ['ink', 'paper'],
  ['ink', 'paper-2'],
  ['ink', 'paper-3'],
  ['muted', 'paper'],
  ['muted', 'paper-2'],
  ['muted', 'paper-3'],
  ['accent-ink', 'accent'],
  ['paper', 'ink'], // toast and selection bar
  ['danger', 'paper'],
  ['danger', 'paper-2'],
  ['white', 'danger'], // danger Button
]

const uiPairs: Array<[string, string]> = [
  ['focus', 'paper'],
  ['focus', 'paper-2'],
  ['muted', 'paper-3'], // toggle track edge and thumb
]

const light = { ...colors(':root') }
const dark = { ...light, ...colors(":root[data-theme='dark']") }

describe.each([
  ['light', light],
  ['dark', dark],
])('%s tokens', (_name, set) => {
  it.each(textPairs)('%s on %s has at least 4.5:1', (fg, bg) => {
    expect(contrast(set[fg], set[bg])).toBeGreaterThanOrEqual(4.5)
  })

  it.each(uiPairs)('%s against %s has at least 3:1', (fg, bg) => {
    expect(contrast(set[fg], set[bg])).toBeGreaterThanOrEqual(3)
  })
})

describe('token files', () => {
  it('computes contrast correctly (black on white is 21:1, ink on paper is high)', () => {
    expect(contrast([0, 0, 0], [1, 0, 0])).toBeCloseTo(21, 0)
    expect(contrast(light.ink, light.paper)).toBeGreaterThan(12)
    expect(contrast(light.muted, light.paper)).toBeLessThan(contrast(light.ink, light.paper))
  })

  it('keeps the dark set to the same names as the light set', () => {
    const names = Object.keys(colors(":root[data-theme='dark']"))
    expect(names.filter((n) => !(n in light))).toEqual([])
  })

  it('defines the layers in ascending order', () => {
    const z = [...css.matchAll(/--z-([a-z]+):\s*(\d+)/g)].map((m) => Number(m[2]))
    expect(z).toEqual([...z].sort((a, b) => a - b))
  })
})
