import { Sha256 } from './sha256'

/**
 * Files up to this size are hashed with one `crypto.subtle.digest` call, which needs them in memory at once. Larger
 * ones are hashed a chunk at a time with the JavaScript hasher, which takes minutes for a long video: the engine
 * sends those without waiting for the hash (the server hashes every file it stores).
 */
export const SUBTLE_MAX_BYTES = 64 * 1024 * 1024
export const HASH_CHUNK_BYTES = 4 * 1024 * 1024
/** The resume fingerprint covers this many bytes at the start and at the end of the file. */
export const FINGERPRINT_EDGE_BYTES = 64 * 1024

export type HashResult = {
  /** SHA-256 of the whole file as hex, or null when it was not asked for. */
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
  options: {
    wantSha: boolean
    signal?: { aborted: boolean }
    onProgress?: (done: number, total: number) => void
    /** Take twice as long and leave the rest of the time to others. */
    gentle?: boolean
  },
): Promise<HashResult> {
  const { wantSha, signal, onProgress, gentle } = options
  const fingerprint = await fingerprintOf(file)
  if (!wantSha) return { sha256: null, fingerprint }
  throwIfAborted(signal)
  if (file.size <= SUBTLE_MAX_BYTES) {
    const sha256 = hex(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()))
    onProgress?.(file.size, file.size)
    return { sha256, fingerprint }
  }
  const hasher = new Sha256()
  for (let offset = 0; offset < file.size; offset += HASH_CHUNK_BYTES) {
    throwIfAborted(signal)
    const began = performance.now()
    const chunk = await file.slice(offset, offset + HASH_CHUNK_BYTES).arrayBuffer()
    hasher.update(new Uint8Array(chunk))
    onProgress?.(Math.min(file.size, offset + HASH_CHUNK_BYTES), file.size)
    // At most half of one core and half of the disk's time: an upload is reading the same file.
    if (gentle) await new Promise((resolve) => setTimeout(resolve, performance.now() - began))
  }
  return { sha256: hasher.digestHex(), fingerprint }
}
