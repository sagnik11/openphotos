import { Sha256 } from './sha256'

/** Files up to this size are hashed with one `crypto.subtle.digest` call, which needs them in memory at once. */
export const SUBTLE_MAX_BYTES = 64 * 1024 * 1024
/**
 * Larger files are hashed a chunk at a time with the JavaScript hasher, up to this size. Beyond it the browser
 * sends no hash (the server still hashes every file it stores) and the file is not checked for duplicates first.
 */
export const HASH_MAX_BYTES = 4 * 1024 * 1024 * 1024
export const HASH_CHUNK_BYTES = 4 * 1024 * 1024
/** The resume fingerprint covers this many bytes at the start and at the end of the file. */
export const FINGERPRINT_EDGE_BYTES = 64 * 1024

export type HashResult = {
  /** SHA-256 of the whole file as hex, or null when it was not asked for or the file is over `HASH_MAX_BYTES`. */
  sha256: string | null
  /** SHA-256 of the first and last 64 KiB plus the size: cheap, used to recognise a file after a reload. */
  fingerprint: string
}

const hex = (buffer: ArrayBuffer) =>
  Array.from(new Uint8Array(buffer), (b) => b.toString(16).padStart(2, '0')).join('')

function throwIfAborted(signal: { aborted: boolean } | undefined) {
  if (signal?.aborted) throw new DOMException('aborted', 'AbortError')
}

export async function fingerprintOf(file: Blob): Promise<string> {
  const head = new Uint8Array(await file.slice(0, FINGERPRINT_EDGE_BYTES).arrayBuffer())
  const tail = new Uint8Array(await file.slice(Math.max(0, file.size - FINGERPRINT_EDGE_BYTES)).arrayBuffer())
  const size = new Uint8Array(8)
  new DataView(size.buffer).setBigUint64(0, BigInt(file.size))
  const all = new Uint8Array(head.length + tail.length + size.length)
  all.set(head, 0)
  all.set(tail, head.length)
  all.set(size, head.length + tail.length)
  return hex(await crypto.subtle.digest('SHA-256', all))
}

/** Hashes a file without loading it whole when it is large. Runs in the hash worker, or on the main thread as a fallback. */
export async function hashBlob(
  file: Blob,
  options: { wantSha: boolean; signal?: { aborted: boolean }; onProgress?: (done: number, total: number) => void },
): Promise<HashResult> {
  const { wantSha, signal, onProgress } = options
  const fingerprint = await fingerprintOf(file)
  if (!wantSha || file.size > HASH_MAX_BYTES) return { sha256: null, fingerprint }
  throwIfAborted(signal)
  if (file.size <= SUBTLE_MAX_BYTES) {
    const sha256 = hex(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()))
    onProgress?.(file.size, file.size)
    return { sha256, fingerprint }
  }
  const hasher = new Sha256()
  for (let offset = 0; offset < file.size; offset += HASH_CHUNK_BYTES) {
    throwIfAborted(signal)
    const chunk = await file.slice(offset, offset + HASH_CHUNK_BYTES).arrayBuffer()
    hasher.update(new Uint8Array(chunk))
    onProgress?.(Math.min(file.size, offset + HASH_CHUNK_BYTES), file.size)
  }
  return { sha256: hasher.digestHex(), fingerprint }
}
