/** The tag routes (server/README.md, "Tags"). */
import { apiRequest, getJson, postJson } from '../api/http'
import '../i18n/tags'
import { tagsChanged, type Tag, type TagRef } from './state'

export const MAX_NAME = 200
/** The server's limits for one request (`api/tags.py`). */
export const MAX_PHOTOS = 1000
export const MAX_TAGS = 100

const one = (id: string) => `/api/tags/${encodeURIComponent(id)}`

function parts<T>(all: readonly T[], size: number): T[][] {
  const out: T[][] = []
  for (let at = 0; at < all.length; at += size) out.push(all.slice(at, at + size))
  return out
}

/** After a change (also one that went through in part), everything that shows tags hears of it. */
async function told<T>(sent: Promise<T>): Promise<T> {
  try {
    return await sent
  } finally {
    tagsChanged()
  }
}

export const photoTags = (assetId: string, signal?: AbortSignal) =>
  getJson<{ items: TagRef[] }>(`/api/assets/${encodeURIComponent(assetId)}/tags`, { signal }).then((r) => r.items)

/** Which tags some photos have, and on how many of them each is. */
export async function selectionTags(ids: readonly string[], signal?: AbortSignal): Promise<{ photos: number; tags: Tag[] }> {
  let photos = 0
  const tags = new Map<string, Tag>()
  for (const assetIds of parts(ids, MAX_PHOTOS)) {
    const answer = await postJson<{ photos: number; items: Tag[] }>('/api/tags/selection', { assetIds }, { signal })
    photos += answer.photos
    for (const tag of answer.items) tags.set(tag.id, { ...tag, count: tag.count + (tags.get(tag.id)?.count ?? 0) })
  }
  return { photos, tags: [...tags.values()].sort((a, b) => a.name.localeCompare(b.name)) }
}

/** Adds tags by name (a new name makes a tag) and removes tags by id. Doing it again changes nothing. */
export async function applyTags(ids: readonly string[], { add = [], remove = [] }: { add?: readonly string[]; remove?: readonly string[] }) {
  const added = new Map<string, TagRef>()
  let count = 0
  const send = async () => {
    const [adds, removes] = [parts(add, MAX_TAGS), parts(remove, MAX_TAGS)]
    for (const assetIds of parts(ids, MAX_PHOTOS)) {
      for (let i = 0; i < Math.max(adds.length, removes.length); i++) {
        const answer = await postJson<{ count: number; added: TagRef[] }>('/api/tags/apply', { assetIds, add: adds[i] ?? [], remove: removes[i] ?? [] })
        for (const tag of answer.added) added.set(tag.id, tag)
        if (i === 0) count += answer.count
      }
    }
  }
  await told(send())
  return { count, added: [...added.values()] }
}

export const renameTag = (id: string, name: string, merge = false) => told(apiRequest<TagRef>(one(id), { method: 'PATCH', json: { name, ...(merge && { merge }) } }).then((r) => r.data))
export const deleteTag = (id: string) => told(apiRequest(one(id), { method: 'DELETE' }).then(() => undefined))

/** Names are the same whatever their case (the server keeps the spelling that was there first). */
export const sameName = (a: string, b: string) => a.toLowerCase() === b.toLowerCase()
/** A name as the server will keep it. */
export const cleanName = (name: string) => name.normalize('NFC').trim().replace(/\s+/g, ' ')
