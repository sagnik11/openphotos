/**
 * Pseudo-localisation for en-XA. Every ASCII letter in a message becomes an accented look-alike,
 * the text is lengthened by about 30% and wrapped in brackets. ICU syntax (argument names,
 * plural and select keywords, `#`) is left alone so the message still compiles.
 *
 * Because every ASCII letter changes, any plain-ASCII word left on screen under this locale
 * was not translated, which is what the tests look for.
 */

const ACCENTED: Record<string, string> = {
  a: 'å', b: 'ƀ', c: 'ç', d: 'ð', e: 'é', f: 'ƒ', g: 'ĝ', h: 'ĥ', i: 'í', j: 'ĵ', k: 'ķ', l: 'ļ', m: 'ɱ',
  n: 'ñ', o: 'ö', p: 'þ', q: 'ǫ', r: 'ŕ', s: 'ş', t: 'ţ', u: 'ú', v: 'ṽ', w: 'ŵ', x: 'ẋ', y: 'ý', z: 'ž',
  A: 'Å', B: 'Ɓ', C: 'Ç', D: 'Ð', E: 'É', F: 'Ƒ', G: 'Ĝ', H: 'Ĥ', I: 'Í', J: 'Ĵ', K: 'Ķ', L: 'Ļ', M: 'Ḿ',
  N: 'Ñ', O: 'Ö', P: 'Þ', Q: 'Ǫ', R: 'Ŕ', S: 'Ş', T: 'Ţ', U: 'Ú', V: 'Ṽ', W: 'Ŵ', X: 'Ẋ', Y: 'Ý', Z: 'Ž',
}

const accent = (text: string) => text.replace(/[A-Za-z]/g, (ch) => ACCENTED[ch] ?? ch)

/** Index of the `}` that closes the `{` at `open`. */
function closing(message: string, open: number): number {
  let depth = 0
  for (let i = open; i < message.length; i++) {
    if (message[i] === '{') depth++
    else if (message[i] === '}' && --depth === 0) return i
  }
  throw new Error(`unbalanced ICU message: ${message}`)
}

/** Transforms the text of one argument: `{name}`, `{n, number}`, or a plural/select with its branches. */
function argument(body: string): string {
  const first = body.indexOf(',')
  if (first === -1) return `{${body}}`
  const second = body.indexOf(',', first + 1)
  const type = body.slice(first + 1, second === -1 ? undefined : second).trim()
  if (second === -1 || !['plural', 'select', 'selectordinal'].includes(type)) return `{${body}}`

  const name = body.slice(0, first).trim()
  const rest = body.slice(second + 1)
  let branches = ''
  let i = 0
  while (i < rest.length) {
    const open = rest.indexOf('{', i)
    if (open === -1) break
    const selector = rest.slice(i, open).trim()
    const close = closing(rest, open)
    branches += ` ${selector} {${walk(rest.slice(open + 1, close))}}`
    i = close + 1
  }
  return `{${name}, ${type},${branches} }`
}

/** Walks a message, transforming literal text and leaving argument syntax intact. */
function walk(message: string): string {
  let out = ''
  let i = 0
  while (i < message.length) {
    if (message[i] === '{') {
      const close = closing(message, i)
      out += argument(message.slice(i + 1, close))
      i = close + 1
    } else {
      const next = message.indexOf('{', i)
      const end = next === -1 ? message.length : next
      out += accent(message.slice(i, end))
      i = end
    }
  }
  return out
}

export function pseudoLocalizeMessage(message: string): string {
  const visible = message.replace(/\{[^{}]*\}/g, '').length
  const padding = '~'.repeat(Math.ceil(visible * 0.3))
  return `[${walk(message)}${padding}]`
}

type Messages = { [key: string]: string | Messages }

/** Applies the pseudo-locale to every string in a nested message catalogue. */
export function pseudoLocalize<T extends Messages>(catalogue: T): T {
  const map = (node: Messages): Messages =>
    Object.fromEntries(
      Object.entries(node).map(([key, value]) => [
        key,
        typeof value === 'string' ? pseudoLocalizeMessage(value) : map(value),
      ]),
    )
  return map(catalogue) as T
}
