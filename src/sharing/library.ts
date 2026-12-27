/**
 * The shared library (server/README.md, "Shared library"): the photos of everyone who was invited to the server, for
 * everyone who was. The owner switches it on. Somebody who was only invited to an album gets the answer of a server
 * without one.
 */
import { useEffect, useState } from 'react'
import { apiRequest, getJson, postJson } from '../api/http'
import type { Role } from '../auth/api'

/** `notice`: the user has not been told yet that others see their photos, or that they now see where they were taken. */
export type SharedLibrary = { on: boolean; locations: boolean; notice: boolean }

/** `all`: everyone's photos. `albums`: only the albums shared with them. */
export type LibraryAccess = 'all' | 'albums'
export type SharedMember = {
  id: string
  name: string
  email: string
  role: Role
  access: LibraryAccess
  /** The owner and admins always see everything. */
  fixed: boolean
  disabled: boolean
}
export type SharedLibraryAdmin = { on: boolean; locations: boolean; members: SharedMember[] }
export type SharedLibraryChange = { on?: boolean; locations?: boolean; access?: { userId: string; access: LibraryAccess }[] }

const put = <T>(path: string, json: unknown) => apiRequest<T>(path, { method: 'PUT', json }).then((r) => r.data)

export const fetchSharedLibrary = () => getJson<SharedLibrary>('/api/shared-library', { emit: false })
export const answerSharedNotice = () => postJson<{ notice: boolean }>('/api/shared-library/notice')

export const fetchSharedAdmin = () => getJson<SharedLibraryAdmin>('/api/admin/shared-library')
export const changeSharedLibrary = (change: SharedLibraryChange) => put<SharedLibraryAdmin>('/api/admin/shared-library', change)
export const changeAccess = (userId: string, access: LibraryAccess) =>
  put<SharedLibraryAdmin>(`/api/admin/users/${encodeURIComponent(userId)}/library-access`, { access })

/** The answer for the signed-in user; undefined until it is here, null when there was none. */
export function useSharedLibrary(): SharedLibrary | null | undefined {
  const [answer, setAnswer] = useState<SharedLibrary | null | undefined>(undefined)
  useEffect(() => {
    let here = true
    fetchSharedLibrary().then(
      (said) => here && setAnswer(typeof said?.on === 'boolean' ? said : null),
      () => here && setAnswer(null),
    )
    return () => {
      here = false
    }
  }, [])
  return answer
}
