import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import { mockServer, newWorld } from '../../e2e/authMock'
import { record } from './results'

// Scroll performance of the photo grid in the built client (Chromium): how many thumbnails the
// first screen asks for and how many bytes they are, how many image requests a fast scroll causes,
// long tasks, frame times and memory. The API is mocked (thumbnails are one real 256 px WebP
// served for every photo with a realistic size), so this measures the client alone.
//
// Two grids exist over the life of the project:
//   local   the 0.1.0 client: the library is in localStorage (seeded here), thumbnails are the
//           photos' own URLs, every card is in the DOM.
//   server  the client after OP-030: pages come from GET /api/assets. Chosen automatically when
//           the client's source reads that endpoint. The mocked listing below follows
//           server/README.md "Media delivery"; when the client's contract differs, the grid shows
//           nothing and the test records a clear "skipped" instead of failing: update `listPage`.

const PHOTOS = Number(process.env.PERF_PHOTOS ?? 3000)
const THUMB_FILE = resolve(process.env.PERF_THUMB ?? 'perf-results/thumb.webp')
const FIXTURE = resolve('e2e/fixtures/sunset.png')

function sourceReadsListing(): boolean {
  const pattern = /['"`]\/api\/assets(\?|['"`])/
  const walk = (dir: string): boolean =>
    readdirSync(dir).some((name) => {
      const path = join(dir, name)
      if (statSync(path).isDirectory()) return name !== 'test' && walk(path)
      return /\.(ts|tsx)$/.test(name) && !/\.test\./.test(name) && pattern.test(readFileSync(path, 'utf8'))
    })
  return walk(resolve('src'))
}

function percentile(values: number[], q: number): number | null {
  if (!values.length) return null
  const sorted = [...values].sort((a, b) => a - b)
  return sorted[Math.min(sorted.length - 1, Math.floor((sorted.length - 1) * q))]
}

test('photo grid: first paint, fast scroll, long tasks, memory', async ({ page }) => {
  const haveThumb = existsSync(THUMB_FILE)
  const thumb = readFileSync(haveThumb ? THUMB_FILE : FIXTURE)
  const thumbType = haveThumb ? 'image/webp' : 'image/png'
  const serverGrid = sourceReadsListing()

  type Counter = { requests: number; bytes: number }
  const phases: Record<string, Counter> = {
    load: { requests: 0, bytes: 0 },
    scroll: { requests: 0, bytes: 0 },
    settle: { requests: 0, bytes: 0 },
  }
  let phase = 'load'
  const listRequests: string[] = []

  await page.route('**/__thumbs/**', async (route) => {
    const counter = phases[phase]
    counter.requests += 1
    counter.bytes += thumb.length
    await route.fulfill({
      status: 200,
      contentType: thumbType,
      headers: { 'cache-control': 'private, max-age=31536000, immutable' },
      body: thumb,
    })
  })

  const photos = Array.from({ length: PHOTOS }, (_, i) => ({
    id: `p${i}`,
    name: `IMG_${String(i).padStart(5, '0')}`,
    url: `/__thumbs/p${i}.webp`,
    createdAt: Date.UTC(2026, 11, 20) - i * 600_000,
    favorite: false,
    album: 'Library',
  }))

  if (serverGrid) {
    await mockServer(page, newWorld({ sessionUserId: 'u-owner', keys: 'ready' }))
    const listPage = (cursor: number, limit: number) => {
      const items = photos.slice(cursor, cursor + limit).map((p) => ({
        id: p.id,
        fileName: `${p.name}.jpg`,
        mime: 'image/jpeg',
        kind: 'photo',
        isRaw: false,
        bytes: 3_600_000,
        width: 4032,
        height: 3024,
        durationMs: null,
        previewStatus: 'ready',
        previewError: null,
        takenAt: new Date(p.createdAt).toISOString(),
        variants: { thumb: { etag: p.id, size: thumb.length, mime: thumbType, version: p.id } },
      }))
      const next = cursor + limit < photos.length ? String(cursor + limit) : null
      return { items, nextCursor: next }
    }
    await page.route('**/api/assets?**', async (route) => {
      const url = new URL(route.request().url())
      listRequests.push(url.search)
      const limit = Number(url.searchParams.get('limit') ?? 100)
      const cursor = Number(url.searchParams.get('cursor') ?? 0)
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(listPage(cursor, limit)) })
    })
    await page.route(/\/api\/assets\/[^/?]+\/(thumb|preview)/, async (route) => {
      phases[phase].requests += 1
      phases[phase].bytes += thumb.length
      await route.fulfill({
        status: 200,
        contentType: thumbType,
        headers: { 'cache-control': 'private, max-age=31536000, immutable' },
        body: thumb,
      })
    })
  } else {
    await page.addInitScript((library) => {
      localStorage.setItem('openphotos.library', JSON.stringify(library))
    }, photos)
  }

  // Long tasks and frame times, from before the first script runs.
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, unknown>
    const tasks: Array<{ start: number; duration: number }> = []
    const frames: number[] = []
    w.__perfTasks = tasks
    w.__perfFrames = frames
    w.__perfSampling = false
    try {
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) tasks.push({ start: entry.startTime, duration: entry.duration })
      }).observe({ type: 'longtask', buffered: true })
    } catch {
      // not Chromium
    }
    let last = 0
    const tick = (t: number) => {
      if (w.__perfSampling) {
        if (last) frames.push(t - last)
        last = t
      } else last = 0
      requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })

  const t0 = Date.now()
  await page.goto('/')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(1000)
  const loadMs = Date.now() - t0

  const images = await page.locator('img').count()
  if (images === 0) {
    record('scroll', {
      grid_mode: serverGrid ? 'server (mocked listing)' : 'local (localStorage)',
      skipped: serverGrid
        ? 'the client rendered no images from the mocked GET /api/assets; align listPage in perf/client/scroll.spec.ts with the client contract'
        : 'the client rendered no images',
    })
    test.skip(true, 'no grid rendered')
  }

  const readHeap = async () =>
    page.evaluate(() => {
      ;(window as unknown as { gc?: () => void }).gc?.()
      const memory = (performance as unknown as { memory?: { usedJSHeapSize: number } }).memory
      return memory ? memory.usedJSHeapSize / 1024 / 1024 : null
    })
  const heapStart = await readHeap()
  const firstPaint = { ...phases.load }
  const inViewportImages = await page.evaluate(
    () => [...document.images].filter((img) => img.getBoundingClientRect().top < innerHeight && img.complete).length,
  )

  // A fast flick: 150 frames at 120 px = 18 000 px in about 2.5 seconds, then let it settle.
  phase = 'scroll'
  const scrolled = await page.evaluate(async () => {
    const w = window as unknown as Record<string, unknown>
    const candidates = [...document.querySelectorAll<HTMLElement>('main, body *')].filter((el) => {
      const style = getComputedStyle(el)
      return /(auto|scroll)/.test(style.overflowY) && el.scrollHeight > el.clientHeight + 50
    })
    const scroller: HTMLElement = candidates[0] ?? (document.scrollingElement as HTMLElement)
    const startTop = scroller.scrollTop
    w.__perfSampling = true
    for (let i = 0; i < 150; i++) {
      scroller.scrollTop += 120
      await new Promise((r) => requestAnimationFrame(r))
    }
    w.__perfSampling = false
    return { distance: scroller.scrollTop - startTop, height: scroller.scrollHeight, viewport: scroller.clientHeight }
  })
  phase = 'settle'
  await page.waitForTimeout(1500)
  await page.waitForLoadState('networkidle')

  const heapEnd = await readHeap()
  const stats = await page.evaluate(() => {
    const w = window as unknown as { __perfTasks: Array<{ duration: number }>; __perfFrames: number[] }
    return {
      tasks: w.__perfTasks.map((t) => t.duration),
      frames: w.__perfFrames,
      domNodes: document.getElementsByTagName('*').length,
      images: document.images.length,
      loaded: [...document.images].filter((i) => i.complete && i.naturalWidth > 0).length,
    }
  })

  const result = {
    grid_mode: serverGrid ? 'server (mocked listing)' : 'local (localStorage, 0.1.0 grid)',
    photos: PHOTOS,
    thumb_bytes_each: thumb.length,
    thumb_is_webp: haveThumb,
    load_ms: loadMs,
    images_in_dom_at_load: images,
    images_in_viewport_at_load: inViewportImages,
    first_paint_thumbs: firstPaint.requests,
    first_screen_thumb_bytes: firstPaint.bytes,
    list_requests: listRequests.length,
    scroll_distance_px: scrolled.distance,
    scroll_height_px: scrolled.height,
    requests_during_scroll: phases.scroll.requests + phases.settle.requests,
    scroll_thumb_bytes: phases.scroll.bytes + phases.settle.bytes,
    long_tasks: stats.tasks.length,
    long_task_total_ms: Math.round(stats.tasks.reduce((a, b) => a + b, 0)),
    long_task_max_ms: Math.round(Math.max(0, ...stats.tasks)),
    frames: stats.frames.length,
    frame_ms_p50: percentile(stats.frames, 0.5),
    frame_ms_p95: percentile(stats.frames, 0.95),
    frames_over_50ms: stats.frames.filter((f) => f > 50).length,
    heap_mb_start: heapStart && Math.round(heapStart * 10) / 10,
    heap_mb_end: heapEnd && Math.round(heapEnd * 10) / 10,
    dom_nodes: stats.domNodes,
    images_in_dom: stats.images,
    images_loaded: stats.loaded,
  }
  record('scroll', result)
  console.log(JSON.stringify(result, null, 1))
  expect(stats.images).toBeGreaterThan(0)
})
