/** Turns the text of the search box into filters. Loads when the box is used; the text stays in this tab's memory. */
import type { FilterState } from '../filters/model'
import { applyParts } from './apply'
import { contextAt, loadNames } from './context'
import { parse, restOf, wordsKey, type Parsed } from './parse'
import { understood } from './understood'

/** Enter waits this long for the names. After that it goes on without them. */
const WAIT_MS = 1_500

/** What the user turned back into text, by its words, until the box is emptied. */
let refused: ReadonlySet<string> = new Set()
export const keepAsText = (words: string) => void (refused = new Set([...refused, wordsKey(words)]))
export const startAnew = () => void (refused = new Set())

/** What some words mean, as the user said. */
export type Chosen = { words: string; key: string }

export function read(text: string, pathname: string, chosen?: Chosen): Parsed {
  const words = chosen && wordsKey(chosen.words)
  return parse(text, contextAt(pathname), {
    refused: words ? new Set([...refused].filter((r) => r !== words)) : refused,
    chosen: words ? new Map([[words, chosen!.key]]) : undefined,
  })
}

export type Understanding = {
  /** The filters with those of the text; `q` is what is left of it. */
  apply: (state: FilterState) => FilterState
  rest: string
  favorites: boolean
  /** To be called when it is applied, so that each filter can be words again. */
  keep: () => void
}

/** Null when the text is only a description. */
export async function understand(text: string, pathname: string, chosen?: Chosen): Promise<Understanding | null> {
  await Promise.race([loadNames(), new Promise((resolve) => setTimeout(resolve, WAIT_MS))])
  const parsed = read(text, pathname, chosen)
  const { parts, rest } = parsed
  if (parts.length === 0) return null
  return {
    apply: (state) => ({ ...applyParts(state, parts, parsed), q: rest }),
    rest,
    favorites: parts.some((p) => p.meaning.kind === 'favorites'),
    keep() {
      const { words: earlier } = understood.get()
      let now = rest
      let left = parts
      understood.set({
        words: new Map([...earlier, ...parts.map((p) => [p.key, p.words] as const)]),
        back(key, q) {
          const part = left.find((p) => p.key === key)
          const words = part?.words ?? earlier.get(key) ?? ''
          keepAsText(words)
          if (!part || q.trim() !== now) return `${words} ${q}`.trim()
          // Where it was in the text.
          left = left.filter((p) => p !== part)
          return (now = restOf(text, left))
        },
      })
    },
  }
}
