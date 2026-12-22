import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { syntheticLibrary } from '../src/test/timeline'
import { aspectOf, encodeIndex, FLAG_VIDEO, MEDIA_TYPE, type IndexEntry } from '../src/timeline/format'
import { mockLibrary, PNG } from './libraryMock'

// Scrolling a 100 000-item timeline (OP-035) in all three engines, against a mocked server: the index is the
// synthetic library of the layout benchmark (sessions over many years, DSLR frames in both orientations, phone
// shots, panoramas, 5 % videos), rows are made on request, every thumbnail is one small PNG.
//
//  - Frame time: while the page scrolls by 120 px every frame, each frame's main-thread work is timed from its
//    requestAnimationFrame callback to the first task after it (by then style, layout and paint of that frame are
//    done). p95 must be at most 16.7 ms. The interval between frames is reported too.
//  - The DOM stays bounded: the number of tiles in it is sampled every frame.
//  - A fast fling (two screens every 16 ms, with wheel events) asks for few thumbnails and few rows: tiles flown
//    past are never fetched.
//  - A scrubber click shows the target month's tiles within 100 ms.
//
// The same budgets hold for the list and the bento grid (OP-038). The list has a plain scrollbar, so no scrubber.

const N = 100_000
test.describe.configure({ timeout: 180_000 })

const iso = (key: number) => new Date(Math.floor(key / 1000)).toISOString().slice(0, 23).replace('Z', '') + String(key % 1000).padStart(3, '0')

function rowOf(entry: IndexEntry) {
  const aspect = aspectOf(entry.aspect) ?? 1
  const width = aspect >= 1 ? 6000 : Math.round(6000 * aspect)
  const height = aspect >= 1 ? Math.round(6000 / aspect) : 6000
  const video = (entry.flags & FLAG_VIDEO) !== 0
  const sortKey = iso(entry.key)
  return {
    id: entry.id,
    kind: video ? 'video' : 'photo',
    mime: video ? 'video/mp4' : 'image/jpeg',
    fileName: `DSC_${entry.id.slice(-6)}.JPG`,
    isRaw: false,
    pair: null,
    takenAt: { local: sortKey.slice(0, 19), tzOffsetMin: 60, source: 'exif' },
    sortKey,
    uploadedAt: '2026-12-01T00:00:00Z',
    width,
    height,
    durationMs: video ? entry.durationMs : null,
    thumbhash: 'IosCBYBoZluJiIiEd5iIgFiMoLUH',
    color: '#c08850',
    favorite: false,
    rev: 1,
    previewStatus: 'ready',
    previewError: null,
    videoStatus: video ? 'ready' : null,
    variants: { original: 'o', thumb: 't', thumb_s: 's', thumb_m: 'm', preview: 'p' },
  }
}

type Counters = { thumbs: number; rows: number; rowIds: number }

async function mockBigLibrary(page: Page) {
  const entries = syntheticLibrary(N)
  const byId = new Map(entries.map((e) => [e.id, e]))
  const payload = Buffer.from(encodeIndex(entries, 1))
  const counters: Counters = { thumbs: 0, rows: 0, rowIds: 0 }
  await mockLibrary(page, [])
  // Registered after the library mock, so these answer first.
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/library') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ assets: N, favorites: 0, albums: 0, syncToken: '1' }) })
    }
    if (path === '/api/timeline/index') {
      return route.fulfill({ status: 200, headers: { 'content-type': MEDIA_TYPE, etag: '"tl1-perf"' }, body: payload })
    }
    if (path === '/api/assets/rows') {
      const ids = (request.postDataJSON() as { ids: string[] }).ids
      counters.rows++
      counters.rowIds += ids.length
      const items = ids.map((id) => byId.get(id)).filter((e): e is IndexEntry => !!e).map(rowOf)
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items, missing: [], syncToken: '1' }) })
    }
    if (/^\/api\/assets\/[^/]+\/thumb/.test(path)) {
      counters.thumbs++
      return route.fulfill({ contentType: 'image/png', headers: { 'cache-control': 'private, max-age=31536000, immutable' }, body: PNG })
    }
    return route.fallback()
  })
  return counters
}

/** Frame sampling, installed before the app's first script. */
async function installSampler(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, unknown>
    const work: number[] = []
    const intervals: number[] = []
    const tiles: number[] = []
    w.__perf = { work, intervals, tiles, sampling: false }
    const channel = new MessageChannel()
    let frameStart = 0
    channel.port1.onmessage = () => {
      const perf = w.__perf as { sampling: boolean }
      if (perf.sampling && frameStart) work.push(performance.now() - frameStart)
    }
    let last = 0
    const tick = (t: number) => {
      const perf = w.__perf as { sampling: boolean }
      if (perf.sampling) {
        if (last) intervals.push(t - last)
        last = t
        frameStart = performance.now()
        // The first task after this frame's rendering: its time minus the frame's start is the frame's work.
        channel.port2.postMessage(0)
        tiles.push(document.querySelectorAll('.timeline [data-index]').length)
      } else {
        last = 0
      }
      requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })
}

const percentile = (values: number[], q: number) => {
  const sorted = [...values].sort((a, b) => a - b)
  return sorted[Math.min(sorted.length - 1, Math.floor((sorted.length - 1) * q))] ?? 0
}

/** Scrolls by 120 px every frame for 240 frames (about 29 000 px, four seconds), as a trackpad flick would. */
const scrollSteadily = (page: Page) =>
  page.evaluate(async () => {
    const perf = (window as unknown as { __perf: { work: number[]; intervals: number[]; tiles: number[]; sampling: boolean } }).__perf
    perf.work.length = 0
    perf.intervals.length = 0
    perf.tiles.length = 0
    perf.sampling = true
    for (let i = 0; i < 240; i++) {
      window.scrollBy(0, 120)
      await new Promise((r) => requestAnimationFrame(r))
    }
    await new Promise((r) => setTimeout(r, 50))
    perf.sampling = false
    return { work: [...perf.work], intervals: [...perf.intervals], tiles: [...perf.tiles] }
  })

for (const view of ['timeline', 'list', 'bento'] as const) {
  test(`100 000 items, ${view}: frame time, bounded DOM, bounded requests in a fling${view === 'list' ? '' : ', fast scrubber jumps'}`, async ({ page, browserName }, info) => {
    await run(page, browserName, info, view)
  })
}

async function run(page: Page, browserName: string, info: TestInfo, view: 'timeline' | 'list' | 'bento') {
  const counters = await mockBigLibrary(page)
  await installSampler(page)
  await page.goto(view === 'timeline' ? '/' : `/?view=${view}`)
  const grid = page.getByRole('grid', { name: 'Photos' })
  await expect(grid).toHaveAttribute('data-count', String(N), { timeout: 30_000 })
  await expect(grid).toHaveAttribute('data-view', view === 'timeline' ? 'justified' : view)
  await expect(grid.locator('[data-index]').first()).toBeVisible()
  await page.waitForTimeout(1500)
  const scrollHeight = await page.evaluate(() => document.documentElement.scrollHeight)
  expect(scrollHeight).toBeGreaterThan(1_000_000)

  // 1. Steady scrolling.
  const steady = await scrollSteadily(page)
  const result = {
    engine: browserName,
    view,
    frames: steady.work.length,
    work_p50: Number(percentile(steady.work, 0.5).toFixed(2)),
    work_p95: Number(percentile(steady.work, 0.95).toFixed(2)),
    work_max: Number(Math.max(...steady.work).toFixed(2)),
    interval_p50: Number(percentile(steady.intervals, 0.5).toFixed(2)),
    interval_p95: Number(percentile(steady.intervals, 0.95).toFixed(2)),
    tiles_max: Math.max(...steady.tiles),
  }

  // 2. A fast fling to far down the timeline: two screens every 16 ms with wheel events, for 1.5 seconds.
  await page.waitForTimeout(1000)
  const before = { ...counters }
  const flingTiles = await page.evaluate(
    () =>
      new Promise<number>((resolve) => {
        const started = performance.now()
        let max = 0
        const timer = setInterval(() => {
          max = Math.max(max, document.querySelectorAll('.timeline [data-index]').length)
          if (performance.now() - started > 1500) {
            clearInterval(timer)
            return resolve(max)
          }
          window.dispatchEvent(new WheelEvent('wheel', { deltaY: 2 * innerHeight }))
          window.scrollBy(0, 2 * innerHeight)
        }, 16)
      }),
  )
  const flown = { thumbs: counters.thumbs - before.thumbs, rows: counters.rows - before.rows, rowIds: counters.rowIds - before.rowIds }
  // Once it stops, the tiles where it stopped load.
  await page.waitForTimeout(1500)
  const settled = { thumbs: counters.thumbs - before.thumbs, rowIds: counters.rowIds - before.rowIds }

  // 3. The scrubber: a click near the bottom of the track shows that month's tiles within 100 ms.
  const track = page.getByRole('slider', { name: 'Jump to date' })
  const box = view === 'list' ? null : (await track.boundingBox())!
  const jump = !box ? 0 : await page.evaluate(
    ({ x, y }) =>
      new Promise<number>((resolve) => {
        const target = document.elementFromPoint(x, y) as HTMLElement
        const before = document.querySelector('.timeline [data-index]')?.getAttribute('data-index')
        const started = performance.now()
        target.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: x, clientY: y, button: 0, pointerId: 1, pointerType: 'mouse', isPrimary: true }))
        target.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: x, clientY: y, button: 0, pointerId: 1, pointerType: 'mouse', isPrimary: true }))
        const check = () => {
          const cells = [...document.querySelectorAll<HTMLElement>('.timeline [data-index]')]
          const visible = cells.find((c) => {
            const r = c.getBoundingClientRect()
            return r.bottom > 0 && r.top < innerHeight
          })
          if (visible && visible.getAttribute('data-index') !== before) return resolve(performance.now() - started)
          if (performance.now() - started > 2000) return resolve(Number.POSITIVE_INFINITY)
          requestAnimationFrame(check)
        }
        check()
      }),
    { x: box.x + box.width / 2, y: box.y + box.height * 0.9 },
  )

  // 4. The engine's floor on this machine: the same scrolling over a plain tall page, in the same page.
  await page.evaluate(() => {
    document.body.innerHTML = '<div style="height:3000000px;background:repeating-linear-gradient(#eee 0 10px,#ccc 10px 20px)"></div>'
    window.scrollTo(0, 0)
  })
  await page.waitForTimeout(500)
  const floor = await scrollSteadily(page)
  const floorP95 = Number(percentile(floor.work, 0.95).toFixed(2))

  const report = { ...result, floor_work_p95: floorP95, fling_tiles_max: flingTiles, fling_thumbs: flown.thumbs, fling_rows_requests: flown.rows, fling_row_ids: flown.rowIds, settled_thumbs: settled.thumbs, settled_row_ids: settled.rowIds, scrubber_jump_ms: Number(jump.toFixed(1)) }
  console.log(`timeline perf ${JSON.stringify(report)}`)
  await info.attach(`${view}-perf.json`, { body: JSON.stringify(report, null, 1), contentType: 'application/json' })

  expect(result.frames).toBeGreaterThan(200)
  if (floorP95 <= 16.7) {
    expect(result.work_p95).toBeLessThanOrEqual(16.7)
  } else {
    // Only an engine that cannot scroll a plain page within a frame here (Playwright's WebKit on Windows takes
    // about 30 ms a frame for that): the timeline may add little to it.
    info.annotations.push({ type: 'frame budget', description: `the engine's own floor is ${floorP95} ms a frame on this machine` })
    expect(result.work_p95).toBeLessThanOrEqual(floorP95 + 8)
  }
  // A few screens of tiles, never thousands.
  expect(result.tiles_max).toBeLessThan(400)
  expect(flingTiles).toBeLessThan(400)
  // The fling crosses about 90 screens; the tiles flown past are not fetched.
  expect(flown.thumbs).toBeLessThan(80)
  expect(flown.rowIds).toBeLessThan(600)
  expect(settled.thumbs).toBeLessThan(160)
  expect(jump).toBeLessThan(100)
}
