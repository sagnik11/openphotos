/** Connected apps such as Claude (docs/design/connecting-agents.md): the server's list and switch, and the sign-in service's question. */
import { apiRequest, getJson, postJson } from '../api/http'

export const CONNECT_PATH = '/connect'

export type Permission = 'photos.read' | 'photos.organise'

/** The words for a permission: `agents.permission.<this>`. */
export const wordOf = (permission: Permission) => (permission === 'photos.read' ? 'look' : 'organise')

export type Connection = {
  id: string
  name: string | null
  /** The host the app is described at. */
  site: string
  known: boolean
  permissions: Permission[]
  connectedAt: string
  lastUsedAt: string | null
}

export type Agents = {
  /** False: the operator has switched it off, or the server has no https address. */
  available: boolean
  /** The owner's switch. */
  on: boolean
  /** What to give to the app. */
  url: string
  /** Permissions that open something on this server. */
  permissions: Permission[]
  connections: Connection[]
}

export const getAgents = () => getJson<Agents>('/api/agents')
export const switchAgents = (on: boolean) => apiRequest<Agents>('/api/agents/server', { method: 'PUT', json: { on } }).then((r) => r.data)
export const disconnect = (id: string) => apiRequest('/api/agents/connections/' + encodeURIComponent(id), { method: 'DELETE' }).then(() => {})

/** What the sign-in service says about the app that asks (auth/src/connect.ts). */
export type Asking = {
  name: string | null
  site: string
  known: boolean
  /** The site the answer goes to; `example:` is any program that opens such addresses, null a program on this computer. */
  sendsTo: string | null
  permissions: Permission[]
  stays: boolean
}

/** `query` is the query of the page, signed by the service. */
export const inspectConnect = (query: string) => postJson<Asking>('/api/auth/connect/inspect', { oauth_query: query })

const NEVER = new Set(['javascript:', 'data:', 'blob:', 'vbscript:', 'file:', 'about:'])

/** Sends the answer, and returns the address the browser takes it to. */
export async function answerConnect(query: string, permissions: Permission[] | null, stays: boolean): Promise<string> {
  const body = permissions
    ? { accept: true, scope: [...permissions, ...(stays ? ['offline_access'] : [])].join(' '), oauth_query: query }
    : { accept: false, oauth_query: query }
  const { url } = await postJson<{ url: string }>('/api/auth/oauth2/consent', body)
  if (NEVER.has(new URL(url, window.location.origin).protocol)) throw new Error('not an address to go to')
  return url
}
