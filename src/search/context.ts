/**
 * The names a search text can mean: the user's people, albums, places and tags, from one request for the counts of the whole
 * library. It is sent when the search box is used, after the first pictures, and its answer stays in memory.
 */
import { useSyncExternalStore } from 'react'
import { postJson } from '../api/http'
import type { FacetsAnswer } from '../filters/facets'
import { afterFirstPictures } from '../grid/firstPictures'
import { activeLocale } from '../i18n/format'
import { mlState, onPeopleChanged, peopleWork } from '../ml/state'
import { placeName } from '../places/names'
import { placeTree, type TreeNode } from '../places/tree'
import type { Context, Name, NameKind } from './parse'
import { onTagsChanged } from '../tags/state'
import { understood } from './understood'

type Facets = FacetsAnswer['facets']
export type Names = { names: Name[]; facets: Facets | null }

const NONE: Names = { names: [], facets: null }
/** Albums and people come and get new names: using the box again after this long asks again. */
const KEEP_MS = 5 * 60_000

let known = NONE
let at = 0
let asking: Promise<void> | null = null
/** Counts what makes an answer out of date. */
let turn = 0
const listeners = new Set<() => void>()

function set(next: Names) {
  known = next
  for (const listener of [...listeners]) listener()
}
const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => void listeners.delete(listener)
}

export function namesOf(facets: Facets): Name[] {
  const out: Name[] = []
  for (const p of facets.people ?? []) if (p.name) out.push({ kind: 'person', id: p.id, name: p.name })
  if (facets.place) {
    const codes = new Map(facets.place.countries.map((c) => [c.id, c.countryCode]))
    const walk = (nodes: TreeNode[], parents: TreeNode[]) => {
      for (const node of nodes) {
        const more = {
          kind: 'place' as const,
          id: node.id,
          within: parents.map((p) => p.id),
          ...(codes.has(node.id) && { country: codes.get(node.id) }),
          ...(parents.length > 0 && { detail: [...new Set(parents.map(placeName))].reverse().join(', ') }),
        }
        // By the name the user gave it, and by its own.
        for (const name of new Set([placeName(node), node.name])) out.push({ ...more, name })
        walk(node.children, [...parents, node])
      }
    }
    for (const p of facets.place.personal) out.push({ kind: 'place', id: p.id, name: p.name })
    walk(placeTree(facets.place), [])
  }
  for (const a of facets.album) if (a.name) out.push({ kind: 'album', id: a.id, name: a.name })
  for (const tag of facets.tags ?? []) out.push({ kind: 'tag', id: tag.id, name: tag.name })
  return out
}

/** Asks for the names, unless they are there or on their way. Never fails: without them, dates still work. */
export function loadNames(): Promise<void> {
  const fresh = at > 0 && Date.now() - at < KEEP_MS
  if (!fresh && !asking) ask()
  // Old names are good enough to go on with, not those that were changed here.
  return at > 0 || !asking ? Promise.resolve() : asking
}

function ask() {
  const mine = turn
  const request = new Promise<void>((resolve) => void afterFirstPictures(resolve))
    .then(() => postJson<FacetsAnswer>('/api/facets', {}))
    .then(
      ({ facets }) => {
        if (mine !== turn) return
        at = Date.now()
        set({ names: namesOf(facets), facets })
      },
      () => {},
    )
    .finally(() => {
      if (asking === request) asking = null
    })
  asking = request
}

function outdated() {
  turn++
  at = 0
  asking = null
}
onPeopleChanged(outdated)
onTagsChanged(outdated)

/** Null while the server has not said. */
let people: boolean | null = mlState.get().status === 'unknown' ? null : peopleWork(mlState.get())
mlState.subscribe(() => {
  const ml = mlState.get()
  if (ml.status === 'unknown') {
    // Signed out: nothing of it stays.
    outdated()
    set(NONE)
    understood.forget()
    people = null
    return
  }
  const now = peopleWork(ml)
  if (people !== null && people !== now) outdated()
  people = now
})

const names = () => known
export const useNames = (): Names => useSyncExternalStore(subscribe, names)

const pad = (n: number) => String(n).padStart(2, '0')

/** Time zones south of the tropics, as far as their name tells. A wrong guess shows: the filter says its dates. */
const SOUTHERN =
  /^(Australia|Antarctica)\/|^America\/(Argentina\/|Buenos_Aires|Asuncion|Montevideo|Santiago|Punta_Arenas|Sao_Paulo)|^Africa\/(Johannesburg|Maseru|Mbabane|Maputo|Gaborone|Windhoek|Harare)|^Pacific\/(Auckland|Chatham|Norfolk)|^Atlantic\/Stanley|^Indian\/(Mauritius|Reunion)/
export const isSouthern = (zone = Intl.DateTimeFormat().resolvedOptions().timeZone) => SOUTHERN.test(zone)

/** 0 Sunday to 6 Saturday, where the browser knows the custom of the language and region. */
function weekStart(): number {
  type WithWeek = Intl.Locale & { getWeekInfo?: () => { firstDay: number }; weekInfo?: { firstDay: number } }
  try {
    const locale = new Intl.Locale(navigator.language || activeLocale()) as WithWeek
    return ((locale.getWeekInfo?.() ?? locale.weekInfo)?.firstDay ?? 1) % 7
  } catch {
    return 1
  }
}

const ALL: NameKind[] = ['person', 'place', 'album', 'tag']

/** What a page decides itself, or cannot filter by, is not understood there. */
function kindsAt(pathname: string): { kinds: NameKind[]; favorites: boolean } {
  const [, page, inside] = /^\/(albums|shared|places|people|map)\/?(.*)/.exec(pathname) ?? []
  const but = (...out: NameKind[]) => ({ kinds: ALL.filter((k) => !out.includes(k)), favorites: false })
  if (page === 'map') return but('person', 'tag')
  // Photos and Favorites. From the lists of albums, places and people, Enter goes to Photos.
  if (!page || !inside) return { kinds: ALL, favorites: true }
  if (page === 'places') return but('place')
  if (page === 'people') return but('person')
  if (page === 'shared') return but(...ALL)
  return inside.startsWith('smart/') ? but() : but('album')
}

export function contextAt(pathname: string, now = new Date()): Context {
  const { kinds, favorites } = kindsAt(pathname)
  return {
    today: `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`,
    names: known.names.filter((n) => kinds.includes(n.kind)),
    southern: isSouthern(),
    weekStart: weekStart(),
    favorites,
  }
}
