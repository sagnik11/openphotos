import { execFileSync } from 'node:child_process'
import { createHash, randomBytes } from 'node:crypto'
import { closeSync, mkdtempSync, openSync, readFileSync, rmSync, statSync, writeSync } from 'node:fs'
import { request as httpsRequest } from 'node:https'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, test, type APIResponse, type Page } from '@playwright/test'
import { loadState } from '../lib/stack'

// One very large video through the real production stack: picked in the browser, uploaded by the app, checked by the
// worker, listed, and read back byte for byte. The api must do it in little memory. Too slow for every pull request:
// .github/workflows/large-upload.yml runs it once a week and by hand.

const MIB = 1024 * 1024
const SIZE = Math.round(Number(process.env.LARGE_UPLOAD_GB ?? '3') * 1024) * MIB
/** All processes of the api together. Its container has 1 GiB (compose.yml). */
const API_MEMORY_BUDGET = 512 * MIB

const state = loadState()

type Memory = { rss: number; peakRss: number; cgroupPeak: number | null; oomKills: number | null }

function apiMemory(): Memory {
  const script = join(import.meta.dirname, '..', 'stack.py')
  return JSON.parse(execFileSync('python3', [script, 'memory', 'api'], { encoding: 'utf8' })) as Memory
}

const mib = (bytes: number | null) => (bytes === null ? 'unknown' : `${Math.round(bytes / MIB)} MiB`)

/** A short clip and then a `free` box up to `size`, in blocks that all differ. Never in memory as a whole. */
function writeVideo(path: string, size: number): string {
  const clip = readFileSync(state.clip)
  const hash = createHash('sha256')
  const file = openSync(path, 'w')
  const put = (data: Buffer) => {
    hash.update(data)
    writeSync(file, data)
  }
  put(clip)
  const head = Buffer.alloc(16)
  head.writeUInt32BE(1, 0) // the size follows as 64 bits
  head.write('free', 4, 'latin1')
  head.writeBigUInt64BE(BigInt(size - clip.length), 8)
  put(head)
  const block = randomBytes(MIB)
  for (let left = size - clip.length - head.length, n = 0; left > 0; n++) {
    block.writeUInt32BE(n, 0)
    const piece = block.subarray(0, Math.min(left, MIB))
    put(piece)
    left -= piece.length
  }
  closeSync(file)
  return hash.digest('hex')
}

/** The owner, the keys and the bucket, through the API (the journey test does this in the browser). */
async function firstRun(page: Page) {
  const headers = { 'X-OpenPhotos-CSRF': '1', Origin: state.baseURL }
  const ok = async (response: APIResponse) => {
    expect(response.ok(), `${response.url()}: ${response.status()}`).toBe(true)
    return response
  }
  await ok(
    await page.request.post('/api/auth/setup', {
      headers,
      data: { setupToken: state.setupToken, email: 'owner@example.com', name: 'Olivia Owner', password: `owner-${randomBytes(18).toString('base64url')}` },
    }),
  )
  await ok(await page.request.get('/api/me'))
  const made = (await (await ok(await page.request.post('/api/admin/keys/setup', { headers, data: {} }))).json()) as {
    kit: string
    challenge: { groups: number[] }
  }
  const groups = made.kit.trim().split('-').slice(1)
  await ok(await page.request.post('/api/admin/keys/confirm', { headers, data: { groups: made.challenge.groups.map((n) => groups[n - 1]) } }))
  await ok(await page.request.put('/api/admin/keys/acknowledgements', { headers, data: { diskEncryption: true } }))
  await ok(
    await page.request.put('/api/admin/storage', {
      headers,
      timeout: 180_000,
      data: {
        provider: 's3',
        bucket: state.bucket,
        region: 'us-east-1',
        endpoint: 'http://seaweedfs:8333',
        pathStyle: true,
        prefix: '',
        credentials: { accessKeyId: state.s3Key, secretAccessKey: state.s3Secret },
      },
    }),
  )
}

/** The SHA-256 and length of a file the stack serves, read as a stream. */
async function fetched(page: Page, path: string): Promise<{ sha256: string; bytes: number }> {
  const cookie = (await page.context().cookies()).map((c) => `${c.name}=${c.value}`).join('; ')
  return new Promise((resolve, reject) => {
    const hash = createHash('sha256')
    let bytes = 0
    // Caddy's local CA signs the certificate for localhost.
    httpsRequest(new URL(path, state.baseURL), { headers: { Cookie: cookie }, rejectUnauthorized: false }, (response) => {
      if (response.statusCode !== 200) return reject(new Error(`${path}: ${response.statusCode}`))
      response.on('data', (chunk: Buffer) => {
        hash.update(chunk)
        bytes += chunk.length
      })
      response.on('end', () => resolve({ sha256: hash.digest('hex'), bytes }))
      response.on('error', reject)
    })
      .on('error', reject)
      .end()
  })
}

test(`a video of ${(SIZE / 1024 / MIB).toFixed(1)} GiB, from the file picker to the download`, async ({ page }) => {
  test.setTimeout(45 * 60_000)
  const note = (text: string) => {
    console.log(text)
    test.info().annotations.push({ type: 'measured', description: text })
  }
  const dir = mkdtempSync(join(tmpdir(), 'openphotos-large-'))
  const path = join(dir, 'A001_C001.mp4')
  try {
    const sha256 = writeVideo(path, SIZE)
    expect(statSync(path).size).toBe(SIZE)
    await firstRun(page)
    const idle = apiMemory()

    await page.goto('/')
    const started = Date.now()
    await page.locator('input[type=file]').first().setInputFiles(path)
    await expect(page.getByText(/^Uploads finished/).first()).toBeVisible({ timeout: 30 * 60_000 })
    await expect(page.getByText('Uploads finished with errors')).toHaveCount(0)
    const seconds = (Date.now() - started) / 1000
    note(`uploaded in ${Math.round(seconds)} s, ${(SIZE / MIB / seconds).toFixed(1)} MiB/s with hashing`)

    // Its scratch space (2 GiB) cannot hold the video, so the worker stores it and says so. It must not stay pending.
    const row = async () => {
      const response = await page.request.get('/api/assets?limit=10')
      return ((await response.json()) as { items: { id: string; fileName: string; previewStatus: string; previewError: string | null; videoStatus: string }[] }).items[0]
    }
    await expect.poll(row, { timeout: 5 * 60_000, intervals: [2_000] }).toMatchObject({
      fileName: 'A001_C001.mp4',
      videoStatus: 'ready',
      ...(SIZE > 2048 * MIB ? { previewStatus: 'unsupported', previewError: 'too_large' } : { previewStatus: 'ready' }),
    })
    const uploaded = apiMemory()
    note(`api: ${mib(idle.rss)} idle, at most ${mib(uploaded.peakRss)} during the upload (container peak with file cache ${mib(uploaded.cgroupPeak)})`)

    expect(await fetched(page, `/api/assets/${(await row())!.id}/original`)).toEqual({ sha256, bytes: SIZE })
    const after = apiMemory()
    note(`api: at most ${mib(after.peakRss)} after the download too`)
    expect(after.peakRss, 'peak memory of the api').toBeLessThan(API_MEMORY_BUDGET)
    expect(after.oomKills ?? 0, 'processes the kernel killed for memory').toBe(0)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
