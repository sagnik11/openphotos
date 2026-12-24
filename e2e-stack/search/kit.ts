import { execFileSync, spawn, type ChildProcess } from 'node:child_process'
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, type APIResponse, type Browser, type Page } from '@playwright/test'
import { loadState } from '../lib/stack'

// What the test of smart search and people needs around its story: the pictures, the server's side of things (rows,
// objects, jobs, memory) through stack.py, and the routes of docs/design/search-and-people.md.

export const state = loadState()
export const ORIGIN = new URL(state.baseURL).origin
export const WRITES = { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN }

// --- the pictures ---------------------------------------------------------------------------------------------

export type Picture = { name: string; who: string[]; shows: string; library: 'owner' | 'partner' | 'both' | 'later' }
export const pictures = JSON.parse(readFileSync(join(import.meta.dirname, 'pictures.json'), 'utf8')) as Picture[]
const DIR = join(import.meta.dirname, '..', '.stack', 'pictures')
export const pathOf = (name: string) => join(DIR, name)
export const stem = (name: string) => name.replace(/\.[^.]+$/, '')

/** Where a picture goes on a larger one, in parts of that. */
export type Place = { x: number; y: number; w: number; h: number }

/** An EXIF block that says only: turn this picture a quarter clockwise to see it upright. */
function withTurn(jpeg: Buffer): Buffer {
  const tiff = Buffer.from([0x49, 0x49, 0x2a, 0, 8, 0, 0, 0, 1, 0, 0x12, 0x01, 3, 0, 1, 0, 0, 0, 6, 0, 0, 0, 0, 0, 0, 0])
  const body = Buffer.concat([Buffer.from('Exif\0\0', 'latin1'), tiff])
  const head = Buffer.from([0xff, 0xe1, 0, 0])
  head.writeUInt16BE(body.length + 2, 2)
  return Buffer.concat([jpeg.subarray(0, 2), head, body, jpeg.subarray(2)])
}

/** Parts of some pictures (`cut`, all of it if left out) at known places of a new one. `turned`: stored lying down, as a phone does. */
export async function draw(
  browser: Browser,
  name: string,
  size: { width: number; height: number },
  parts: Array<{ from: string; at: Place; cut?: Place }>,
  turned = false,
): Promise<string> {
  const page = await browser.newPage()
  try {
    const given = parts.map(({ from, at, cut }) => ({
      url: `data:image/${from.endsWith('.png') ? 'png' : 'jpeg'};base64,${readFileSync(pathOf(from)).toString('base64')}`,
      at,
      cut: cut ?? { x: 0, y: 0, w: 1, h: 1 },
    }))
    const base64 = await page.evaluate(
      async ({ given, width, height, turned }) => {
        const canvas = document.createElement('canvas')
        ;[canvas.width, canvas.height] = turned ? [height, width] : [width, height]
        const g = canvas.getContext('2d')!
        if (turned) {
          g.translate(0, width)
          g.rotate(-Math.PI / 2)
        }
        g.fillStyle = '#6b7f8c'
        g.fillRect(0, 0, width, height)
        for (const { url, at, cut } of given) {
          const image = new Image()
          image.src = url
          await image.decode()
          const [w, h] = [image.naturalWidth, image.naturalHeight]
          g.drawImage(image, cut.x * w, cut.y * h, cut.w * w, cut.h * h, at.x * width, at.y * height, at.w * width, at.h * height)
        }
        return canvas.toDataURL('image/jpeg', 0.92).split(',')[1]!
      },
      { given, ...size, turned },
    )
    const jpeg = Buffer.from(base64, 'base64')
    writeFileSync(pathOf(name), turned ? withTurn(jpeg) : jpeg)
    return name
  } finally {
    await page.close()
  }
}

// --- the server from the inside -----------------------------------------------------------------------------------

const TOOL = join(import.meta.dirname, '..', 'stack.py')
export const tool = (...args: string[]) => execFileSync('python3', [TOOL, ...args], { encoding: 'utf8', maxBuffer: 256 * 1024 * 1024 })
export const sql = <T>(query: string) => JSON.parse(tool('sql', query)) as T[]
export const count = (query: string) => sql<{ n: number }>(`SELECT count(*) AS n FROM ${query}`)[0]!.n
/** Those of the keys that are in the bucket. */
export const inBucket = (keys: string[]) => (keys.length === 0 ? [] : (JSON.parse(tool('objects', ...keys)) as string[]))

export type Job = { ts: string; stage?: string; asset_id?: string; outcome?: string; duration_ms?: number; msg?: string; bytes?: number }
export const jobs = () => JSON.parse(tool('jobs')) as Job[]

const MEMORY = join(import.meta.dirname, '..', '.stack', 'memory.jsonl')
let watcher: ChildProcess | undefined
export function watchMemory() {
  watcher = spawn('python3', [TOOL, 'watch'], { stdio: 'inherit' })
}
export const stopWatching = () => void watcher?.kill()

const MIB = 1024 * 1024
/** The most a service used from one moment (ms) on, and whether the kernel killed anything for it. */
export function peak(service: 'api' | 'worker', from = 0): { mib: number; tmpfsMib: number; oomKills: number; samples: number } {
  const lines = existsSync(MEMORY) ? readFileSync(MEMORY, 'utf8').trimEnd().split('\n').slice(0, -1) : []
  const all = lines.map((l) => JSON.parse(l) as { at: number; service: string; bytes: number; tmpfs: number; oomKills: number })
  const mine = all.filter((m) => m.service === service && m.at * 1000 >= from)
  const top = mine.reduce((a, b) => (b.bytes > a.bytes ? b : a), { bytes: 0, tmpfs: 0 })
  return { mib: Math.round(top.bytes / MIB), tmpfsMib: Math.round(top.tmpfs / MIB), oomKills: Math.max(0, ...mine.map((m) => m.oomKills)), samples: mine.length }
}

/** A figure for the job's log and its summary page. */
export function measured(text: string) {
  console.log(`MEASURED ${text}`)
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, `- ${text}\n`)
}

const at = (sorted: number[], part: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * part))]!
export function spread(values: number[]): string {
  const sorted = [...values].sort((a, b) => a - b)
  return sorted.length === 0 ? 'none' : `median ${at(sorted, 0.5)} ms, slowest ${sorted.at(-1)} ms, ${sorted.length} times`
}

// --- the routes ------------------------------------------------------------------------------------------------------

export async function ok(response: APIResponse): Promise<APIResponse> {
  expect(response.ok(), `${response.url()}: ${response.status()} ${response.ok() ? '' : await response.text()}`).toBe(true)
  return response
}
export async function send<T = unknown>(page: Page, method: 'post' | 'put' | 'patch' | 'delete', path: string, data?: unknown): Promise<T> {
  const response = await ok(await page.request[method](`/api${path}`, { headers: WRITES, data }))
  const text = await response.text()
  return (text ? JSON.parse(text) : null) as T
}
export const get = async <T>(page: Page, path: string) => (await (await ok(await page.request.get(`/api${path}`))).json()) as T
export const status = async (page: Page, path: string) => (await page.request.get(`/api${path}`)).status()

export type Feature = {
  available: boolean
  on: boolean | null
  onForMe?: boolean
  state: string
  done: number
  total: number
  failed: number
}
export type Ml = { search: Feature; people: Feature; notice: { version: number; answered: boolean } }
export const ml = (page: Page) => get<Ml>(page, '/ml')

export type Row = { id: string; fileName: string; previewStatus: string; mine?: boolean }
export const listAssets = async (page: Page) => (await get<{ items: Row[] }>(page, '/assets?limit=200')).items

export type Found = { items: Array<{ asset: Row; match: 'name' | 'strong' | 'weak' }>; indexed: number; total: number; ready: boolean }
export type Asked = { status: number; ms: number; answer: Found; text: string }
export async function search(page: Page, body: { text?: string; similarTo?: string; filter?: object; limit?: number }): Promise<Asked> {
  const started = Date.now()
  const response = await page.request.post('/api/search', { headers: WRITES, data: { filter: {}, ...body } })
  const text = await response.text()
  return { status: response.status(), ms: Date.now() - started, answer: (response.ok() ? JSON.parse(text) : { items: [] }) as Found, text }
}

export type Person = { id: string; name: string | null; count: number; coverFaceId: string | null; hidden: boolean }
export type PersonFace = { id: string; assetId: string; quality: number; assignedBy: string }
export type PhotoFace = { id: string; box: [number, number, number, number]; person: { id: string; name: string | null } | null }
export const people = async (page: Page) => (await get<{ items: Person[] }>(page, '/people?hidden=false')).items
export async function facesOf(page: Page, id: string): Promise<PersonFace[]> {
  const all: PersonFace[] = []
  for (let cursor: string | null = ''; cursor !== null; ) {
    const answer: { items: PersonFace[]; nextCursor: string | null } = await get(page, `/people/${id}/faces${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`)
    all.push(...answer.items)
    cursor = answer.nextCursor
  }
  return all
}
export const facesIn = async (page: Page, assetId: string) => (await get<{ items: PhotoFace[] }>(page, `/assets/${assetId}/faces`)).items

/** How much two boxes cover each other: 1 is the same box, 0 is apart. */
export function overlap(a: readonly number[], b: readonly number[]): number {
  const [ax, ay, aw, ah] = a as [number, number, number, number]
  const [bx, by, bw, bh] = b as [number, number, number, number]
  const both = Math.max(0, Math.min(ax + aw, bx + bw) - Math.max(ax, bx)) * Math.max(0, Math.min(ay + ah, by + bh) - Math.max(ay, by))
  return both / (aw * ah + bw * bh - both)
}

/** The owner, the keys and the bucket, through the API (tests/journey.spec.ts does this in the browser). */
export async function firstRun(page: Page, owner: { email: string; name: string; password: string }) {
  await send(page, 'post', '/auth/setup', { setupToken: state.setupToken, ...owner })
  await get(page, '/me')
  const made = await send<{ kit: string; challenge: { groups: number[] } }>(page, 'post', '/admin/keys/setup', {})
  const groups = made.kit.trim().split('-').slice(1)
  await send(page, 'post', '/admin/keys/confirm', { groups: made.challenge.groups.map((n) => groups[n - 1]) })
  await send(page, 'put', '/admin/keys/acknowledgements', { diskEncryption: true })
  await ok(
    await page.request.put('/api/admin/storage', {
      headers: WRITES,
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
