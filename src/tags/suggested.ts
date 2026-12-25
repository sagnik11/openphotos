/** Suggested tags (server/README.md, "Suggested tags"): what smart search sees in the user's own photos. */
import type { TFunction } from 'i18next'
import { apiRequest, getJson, postJson } from '../api/http'
import { wordName } from '../i18n/tagwords'
import { tagsChanged, type TagRef } from './state'

/** `tag`: the one the user has for the word already. */
export type SuggestedWord = { word: string; name: string; tag: TagRef | null }
/** `loading`: the server is still reading what smart search knows, and there may be more. */
export type SuggestedState = 'off' | 'loading' | 'ready'
export type SuggestedWords = { state: SuggestedState; items: Array<SuggestedWord & { count: number }>; off: SuggestedWord[] }
export type SuggestedPhotos = SuggestedWord & { state: SuggestedState; count: number; assetIds: string[] }

/** While the state is `loading`: ask again after these. */
export const NOT_READY_MS = [4_000, 8_000, 15_000, 30_000, 60_000]

const one = (word: string) => `/api/tags/suggested/${encodeURIComponent(word)}`

export const suggestedWords = (signal?: AbortSignal) => getJson<SuggestedWords>('/api/tags/suggested', { signal })
export const suggestedPhotos = (word: string, limit: number, signal?: AbortSignal) => getJson<SuggestedPhotos>(`${one(word)}?limit=${limit}`, { signal })
export const suggestedFor = (assetId: string, signal?: AbortSignal) =>
  getJson<{ items: SuggestedWord[] }>(`/api/assets/${encodeURIComponent(assetId)}/suggested-tags`, { signal }).then((r) => r.items)

/** The tag on the photos in `yes`; for those in `no` the word is not suggested again. */
export async function answerWord(word: string, name: string, { yes = [], no = [] }: { yes?: readonly string[]; no?: readonly string[] }) {
  const answer = await postJson<{ count: number; tag: TagRef | null }>(one(word), { yes, no, name })
  if (yes.length) tagsChanged()
  return answer
}

export const switchWord = (word: string, off: boolean) => apiRequest(one(word), { method: 'PUT', json: { off } }).then(() => undefined)

/** What the tag is called: as the user calls it, or in the language of the page. */
export const nameOf = (t: TFunction, { word, name, tag }: SuggestedWord) => tag?.name ?? wordName(t, word, name)
