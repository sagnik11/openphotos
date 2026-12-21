import { createWriteStream, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { randomBytes } from 'node:crypto'
import { finished } from 'node:stream/promises'
import { expect, test } from '@playwright/test'
import { record } from './results'

// How fast the browser hashes a file before upload (src/upload/hasher.ts, the production path: a
// Web Worker running hashCore.ts, which uses crypto.subtle up to 64 MiB and the JavaScript SHA-256
// above it), for files of a few sizes read from disk. Also measured for reference:
//   read_mb_s    reading the file in 4 MiB slices without hashing (the disk and the File API),
//   native_mb_s  crypto.subtle.digest on 64 MiB buffers: the ceiling any WASM SHA-256 cannot beat.
// If hash MB/s is much below read MB/s, hashing (not the disk) is the bottleneck.

const SIZES_MB = (process.env.PERF_HASH_SIZES_MB ?? '32,100,1024').split(',').map(Number)

async function writeFile(path: string, mb: number): Promise<void> {
  const block = randomBytes(4 * 1024 * 1024)
  const out = createWriteStream(path)
  for (let i = 0; i < Math.ceil((mb * 1024 * 1024) / block.length); i++) {
    if (!out.write(block)) await new Promise<void>((resolve) => out.once('drain', () => resolve()))
  }
  out.end()
  await finished(out)
}

test('hashing throughput in the upload worker', async ({ page }) => {
  const dir = mkdtempSync(join(tmpdir(), 'op-hash-'))
  const results: Record<string, unknown> = {}
  try {
    page.on('pageerror', (e) => console.log('[pageerror]', e.message))
    await page.goto('/perf/client/blank.html')
    for (const mb of SIZES_MB) {
      const path = join(dir, `file-${mb}.bin`)
      await writeFile(path, mb)
      await page.setInputFiles('#file', path)
      const measured = await page.evaluate(async () => {
        const input = document.querySelector<HTMLInputElement>('#file')!
        const file = input.files![0]
        type Hasher = { hash(f: File, o: { signal: AbortSignal; wantSha: boolean }): Promise<{ sha256: string | null }> }
        const modulePath = '/src/upload/hasher.ts'
        const { createWorkerHasher } = (await import(/* @vite-ignore */ modulePath)) as { createWorkerHasher: () => Hasher }
        const hasher = createWorkerHasher()
        const abort = new AbortController()
        // Warm up: worker start and module load are not hashing time.
        await hasher.hash(new File([new Uint8Array(1 << 20)], 'warmup.bin'), { signal: abort.signal, wantSha: true })

        const slice = 4 * 1024 * 1024
        let t = performance.now()
        for (let o = 0; o < file.size; o += slice) await file.slice(o, o + slice).arrayBuffer()
        const readMs = performance.now() - t

        t = performance.now()
        const result = await hasher.hash(file, { signal: abort.signal, wantSha: true })
        const hashMs = performance.now() - t
        return { bytes: file.size, readMs, hashMs, sha: result.sha256 }
      })
      const megabytes = measured.bytes / 1e6
      results[`file_${mb}mb`] = {
        mb: Math.round(megabytes),
        seconds: Math.round(measured.hashMs) / 1000,
        mb_s: Math.round((megabytes / measured.hashMs) * 1000 * 10) / 10,
        read_mb_s: Math.round((megabytes / measured.readMs) * 1000 * 10) / 10,
        sha256: measured.sha,
        path: mb * 1024 * 1024 <= 64 * 1024 * 1024 ? 'crypto.subtle (whole file in memory)' : 'JavaScript SHA-256, 4 MiB at a time',
      }
      rmSync(path, { force: true })
      expect(measured.sha).toMatch(/^[0-9a-f]{64}$/)
    }
    const native = await page.evaluate(async () => {
      const buffer = new Uint8Array(64 * 1024 * 1024)
      for (let i = 0; i < buffer.length; i += 65536) crypto.getRandomValues(buffer.subarray(i, i + 65536))
      const rounds = 8
      const t = performance.now()
      for (let i = 0; i < rounds; i++) await crypto.subtle.digest('SHA-256', buffer)
      return (rounds * buffer.length) / 1e6 / ((performance.now() - t) / 1000)
    })
    results.native_digest = { mb: 512, mb_s: Math.round(native * 10) / 10, seconds: null }
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
  record('hash', results)
  console.log(JSON.stringify(results, null, 1))
})
