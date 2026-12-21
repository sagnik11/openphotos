import { describe, expect, it } from 'vitest'
import { fingerprintOf, hashBlob, SUBTLE_MAX_BYTES } from './hashCore'
import { Sha256 } from './sha256'

const hex = (buf: ArrayBuffer) => Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('')
const subtle = async (data: Uint8Array) => hex(await crypto.subtle.digest('SHA-256', data as BufferSource))

function pattern(length: number): Uint8Array {
  const data = new Uint8Array(length)
  for (let i = 0; i < length; i++) data[i] = (i * 31 + (i >> 8)) & 0xff
  return data
}

describe('Sha256 (incremental)', () => {
  it('matches the known vectors', () => {
    expect(new Sha256().digestHex()).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')
    expect(new Sha256().update(new TextEncoder().encode('abc')).digestHex()).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    )
  })

  it.each([0, 1, 55, 56, 63, 64, 65, 119, 120, 128, 1000, 100_003])('matches crypto.subtle for %i bytes', async (length) => {
    const data = pattern(length)
    expect(new Sha256().update(data).digestHex()).toBe(await subtle(data))
  })

  it('gives the same digest however the input is split', async () => {
    const data = pattern(10_000)
    const hasher = new Sha256()
    for (let at = 0, step = 1; at < data.length; at += step, step = (step * 3 + 1) % 977) {
      hasher.update(data.subarray(at, Math.min(data.length, at + step)))
    }
    expect(hasher.digestHex()).toBe(await subtle(data))
  })
})

describe('hashBlob', () => {
  it('hashes small files with crypto.subtle and fingerprints them', async () => {
    const data = pattern(5000)
    const result = await hashBlob(new Blob([data as BlobPart]), { wantSha: true })
    expect(result.sha256).toBe(await subtle(data))
    expect(result.fingerprint).toMatch(/^[0-9a-f]{64}$/)
  })

  it('returns only the fingerprint when no hash is wanted', async () => {
    const result = await hashBlob(new Blob([pattern(10)] as BlobPart[]), { wantSha: false })
    expect(result.sha256).toBeNull()
  })

  it('hashes a file above the subtle limit chunk by chunk', async () => {
    const size = SUBTLE_MAX_BYTES + 12_345
    const data = pattern(size)
    const progress: number[] = []
    const result = await hashBlob(new Blob([data as BlobPart]), { wantSha: true, onProgress: (done) => progress.push(done) })
    expect(result.sha256).toBe(await subtle(data))
    expect(progress.length).toBeGreaterThan(2)
    expect(progress[progress.length - 1]).toBe(size)
  }, 30_000)

  it('stops when aborted', async () => {
    const signal = { aborted: true }
    await expect(hashBlob(new Blob([pattern(10)] as BlobPart[]), { wantSha: true, signal })).rejects.toMatchObject({ name: 'AbortError' })
  })

  it('fingerprints differ when the content at either edge differs', async () => {
    const a = pattern(200_000)
    const b = pattern(200_000)
    b[b.length - 1] ^= 1
    expect(await fingerprintOf(new Blob([a as BlobPart]))).not.toBe(await fingerprintOf(new Blob([b as BlobPart])))
  })
})
