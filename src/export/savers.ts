import { ApiError, emitApiEvent, errorFromResponse, isApiError } from '../api/http'
import { clickDownload } from '../download'
import type { ExportApi, PartLink, Problem } from './api'

/**
 * How a part reaches the disk.
 *
 *  - `saveToFolder`: into a folder the user picked (Chromium's File System Access API). The page reads the archive
 *    itself and writes it piece by piece, so it knows the part is whole: a file only appears under its name when
 *    every byte the server announced was written.
 *  - `saveWithBrowser`: the browser's own download manager, everywhere else. A page is not told how such a download
 *    ends, so the server is asked how far it got with sending; "sent" means the server sent all of it.
 */
export type FailureReason = 'network' | 'file' | 'disk' | 'permission' | 'server' | 'session' | 'not-started'

export class SaveError extends Error {
  readonly reason: FailureReason
  /** The photo whose file in the bucket could not be read (`file`). */
  readonly problem: Problem | null
  constructor(reason: FailureReason, problem: Problem | null = null) {
    super(reason)
    this.name = 'SaveError'
    this.reason = reason
    this.problem = problem
  }
}

/** Failures that trying the same part again, now, cannot fix. */
export const isFinal = (reason: FailureReason) => reason !== 'network' && reason !== 'server'

export const reasonOf = (error: unknown): FailureReason => {
  if (error instanceof SaveError) return error.reason
  if (isApiError(error)) return error.network ? 'network' : error.status === 401 ? 'session' : 'server'
  return 'network'
}

export const supportsFolder = () => typeof (window as FolderWindow).showDirectoryPicker === 'function'

type FolderWindow = Window & {
  showDirectoryPicker?: (options: { id: string; mode: 'readwrite'; startIn: 'downloads' }) => Promise<FileSystemDirectoryHandle>
}

/** Asks for the folder to save into; null when the user closes the picker. */
export async function pickFolder(): Promise<FileSystemDirectoryHandle | null> {
  try {
    return await (window as FolderWindow).showDirectoryPicker!({ id: 'openphotos-export', mode: 'readwrite', startIn: 'downloads' })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null
    throw error
  }
}

const STALL_MS = 60_000

const diskError = (error: unknown) =>
  new SaveError(error instanceof DOMException && error.name === 'NotAllowedError' ? 'permission' : 'disk')

async function exists(folder: FileSystemDirectoryHandle, name: string): Promise<boolean> {
  try {
    await folder.getFileHandle(name)
    return true
  } catch (error) {
    if (error instanceof DOMException && error.name === 'NotFoundError') return false
    if (error instanceof DOMException && error.name === 'TypeMismatchError') return true
    throw diskError(error)
  }
}

/** `name`, or `name (2)` and so on: a file that was in the folder before is never written over. */
async function freeName(folder: FileSystemDirectoryHandle, name: string): Promise<string> {
  const stem = name.replace(/\.zip$/, '')
  let candidate = name
  for (let n = 2; await exists(folder, candidate); n++) candidate = `${stem} (${n}).zip`
  return candidate
}

export type SaveOptions = {
  signal: AbortSignal
  onBytes: (received: number) => void
  /** The name this part was saved under in this folder before: it is replaced. */
  replaces?: string
  stallMs?: number
}

/** Writes the part into the folder and resolves with its file name. Nothing of a failed part stays behind. */
export async function saveToFolder(folder: FileSystemDirectoryHandle, link: PartLink, api: ExportApi, options: SaveOptions): Promise<string> {
  const { signal, onBytes, stallMs = STALL_MS } = options
  const connection = new AbortController()
  const abort = () => connection.abort()
  signal.addEventListener('abort', abort, { once: true })
  let timer = setTimeout(abort, stallMs)
  const alive = () => {
    clearTimeout(timer)
    timer = setTimeout(abort, stallMs)
  }
  try {
    let response: Response
    try {
      response = await fetch(link.url, { credentials: 'same-origin', signal: connection.signal })
    } catch {
      signal.throwIfAborted()
      throw new SaveError('network')
    }
    if (!response.ok || !response.body) {
      if (response.status === 401) emitApiEvent('unauthenticated')
      const body: unknown = await response.json().catch(() => null)
      throw response.ok ? new ApiError({ status: 0 }) : errorFromResponse(response.status, body, null)
    }

    const name = options.replaces ?? (await freeName(folder, link.fileName))
    const isNew = options.replaces === undefined || !(await exists(folder, name))
    let file: FileSystemWritableFileStream
    try {
      file = await (await folder.getFileHandle(name, { create: true })).createWritable()
    } catch (error) {
      if (isNew) await folder.removeEntry(name).catch(() => {})
      throw diskError(error)
    }
    try {
      const reader = response.body.getReader()
      let received = 0
      for (;;) {
        let next: ReadableStreamReadResult<Uint8Array<ArrayBuffer>>
        alive()
        try {
          next = await reader.read()
        } catch {
          signal.throwIfAborted()
          throw new SaveError('network')
        }
        if (next.done) break
        clearTimeout(timer) // a slow disk is not a stalled connection
        try {
          await file.write(next.value)
        } catch (error) {
          throw diskError(error)
        }
        received += next.value.byteLength
        onBytes(received)
      }
      if (received !== link.bytes) throw new SaveError('network')
      try {
        await file.close()
      } catch (error) {
        throw diskError(error)
      }
      return name
    } catch (error) {
      connection.abort()
      // The browser wrote to a temporary file: what was there under the name before is untouched.
      await file.abort().catch(() => {})
      if (isNew) await folder.removeEntry(name).catch(() => {})
      if (error instanceof SaveError && error.reason === 'network') throw (await brokenAt(link, api, signal)) ?? error
      throw error
    }
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', abort)
  }
}

/** A broken connection looks the same to the browser whatever broke it; the server knows if it was a file. */
async function brokenAt(link: PartLink, api: ExportApi, signal: AbortSignal): Promise<SaveError | null> {
  try {
    const { state, problem } = await api.progress(link, signal)
    return state === 'stopped' && problem ? new SaveError('file', problem) : null
  } catch {
    signal.throwIfAborted()
    return null
  }
}

const POLL_MS = 1500
/** The browser may ask where to save first, and a download it resumes shows up as stopped for a moment. */
const START_MS = 120_000
const RESUME_MS = 10_000
const LOST_POLLS = 40

export const pause = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(signal.reason as Error)
    const stop = () => {
      clearTimeout(timer)
      reject(signal.reason as Error)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', stop)
      resolve()
    }, ms)
    signal.addEventListener('abort', stop, { once: true })
  })

/** Hands the part to the browser. `sent`: the server sent all of it. `unsure`: nobody can tell. */
export async function saveWithBrowser(
  link: PartLink,
  api: ExportApi,
  { signal, onBytes }: SaveOptions,
  trigger: (url: string) => void = clickDownload,
): Promise<'sent' | 'unsure'> {
  trigger(link.url)
  let waited = 0
  let stopped = 0
  let lost = 0
  for (;;) {
    await pause(POLL_MS, signal)
    let progress
    try {
      progress = await api.progress(link, signal)
      lost = 0
    } catch (error) {
      signal.throwIfAborted()
      if (isApiError(error) && error.status === 401) throw error
      // The server was restarted and forgot, or cannot be reached: the download itself may be fine.
      if ((isApiError(error) && error.status === 404) || ++lost >= LOST_POLLS) return 'unsure'
      continue
    }
    onBytes(progress.sent)
    if (progress.state === 'sent') return 'sent'
    if (progress.problem) throw new SaveError('file', progress.problem)
    waited = progress.state === 'waiting' ? waited + POLL_MS : 0
    stopped = progress.state === 'stopped' ? stopped + POLL_MS : 0
    if (waited >= START_MS) throw new SaveError('not-started')
    if (stopped >= RESUME_MS) throw new SaveError('network')
  }
}
