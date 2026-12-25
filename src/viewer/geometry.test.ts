import { describe, expect, it, vi } from 'vitest'
import { dateSourceKind, extensionOf, formatAperture, formatCoordinates, formatOffset, formatShutter, megapixels } from './format'
import { levelFor, levelGeometry, parseManifest, tileBounds, tileKey, tilesIn, tileUrlOf } from './tiles'
import { TileLoader } from './tileLoader'
import { SEEK_SECONDS, videoKey } from './videoKeys'
import { clampView, fitScale, fitView, isZoomed, limitsFor, panBy, spotOf, toggleTarget, viewAt, visibleRect, wheelFactor, wheelPixels, zoomTo } from './zoom'

const image = { width: 6000, height: 4000 }
const box = { width: 1200, height: 800 }

describe('zoom geometry', () => {
  it('fits the picture without enlarging it, and centres it', () => {
    expect(fitScale(image, box)).toBe(0.2)
    expect(fitScale({ width: 400, height: 300 }, box)).toBe(1)
    const limits = limitsFor(image, { width: 1200, height: 1000 }, false)
    expect(fitView(image, { width: 1200, height: 1000 }, limits)).toEqual({ scale: 0.2, x: 0, y: 100 })
  })

  it('zooms to 200 % with tiles, 100 % over the preview alone, and at least four times fit', () => {
    expect(limitsFor(image, box, true)).toEqual({ fit: 0.2, min: 0.2, max: 2 })
    expect(limitsFor(image, box, false).max).toBe(1)
    expect(limitsFor({ width: 400, height: 300 }, box, false).max).toBe(4)
  })

  it('keeps the point under the cursor in place and the picture on screen', () => {
    const limits = limitsFor(image, box, true)
    const fit = fitView(image, box, limits)
    const at = { x: 300, y: 200 }
    const zoomed = zoomTo(fit, 1, at, image, box, limits)
    expect(zoomed.scale).toBe(1)
    // The image pixel under the cursor (1500, 1000) is still under it.
    expect((at.x - zoomed.x) / zoomed.scale).toBeCloseTo(1500)
    expect((at.y - zoomed.y) / zoomed.scale).toBeCloseTo(1000)
    // Panning stops at the edges.
    expect(panBy(zoomed, 10_000, 10_000, image, box, limits)).toEqual({ scale: 1, x: 0, y: 0 })
    expect(panBy(zoomed, -10_000, -10_000, image, box, limits)).toEqual({ scale: 1, x: -4800, y: -3200 })
    expect(clampView({ scale: 99, x: 0, y: 0 }, image, box, limits).scale).toBe(2)
  })

  it('toggles between fit and 100 % (twice fit for a small picture)', () => {
    const limits = limitsFor(image, box, true)
    const fit = fitView(image, box, limits)
    expect(isZoomed(fit, limits)).toBe(false)
    expect(toggleTarget(fit, limits)).toBe(1)
    expect(toggleTarget({ ...fit, scale: 0.7 }, limits)).toBe(0.2)
    const small = limitsFor({ width: 400, height: 300 }, box, false)
    expect(toggleTarget(fitView({ width: 400, height: 300 }, box, small), small)).toBe(2)
  })

  it('reports the visible part in image pixels', () => {
    expect(visibleRect({ scale: 1, x: -1000, y: -500 }, image, box)).toEqual({ left: 1000, top: 500, right: 2200, bottom: 1300 })
  })

  it('shows the same spot of a smaller copy as large as in the original', () => {
    const small = { width: 1500, height: 1000 }
    const limits = limitsFor(image, box, true)
    const reach = 12_000
    const own = limitsFor(small, box, false, reach)
    expect(limitsFor(small, box, false).max).toBe(3.2) // without `reach` it could not follow to 200 %
    expect(own.max).toBe(8)
    const view = zoomTo(fitView(image, box, limits), 2, { x: 900, y: 300 }, image, box, limits)
    const spot = spotOf(view, image, box)
    expect(spot.long).toBe(12_000)
    const other = viewAt(spot, small, box, own)
    expect(other.scale).toBe(8)
    expect(visibleRect(other, small, box).left / small.width).toBeCloseTo(visibleRect(view, image, box).left / image.width)
    expect(visibleRect(other, small, box).top / small.height).toBeCloseTo(visibleRect(view, image, box).top / image.height)
    // And back, to where it came from.
    const again = viewAt(spotOf(other, small, box), image, box, limits)
    expect(again.x).toBeCloseTo(view.x)
    expect(again.y).toBeCloseTo(view.y)
  })

  it('normalises wheel units and caps a single turn', () => {
    expect(wheelPixels({ deltaY: 3, deltaMode: 1 }, 800)).toBe(48)
    expect(wheelPixels({ deltaY: 1, deltaMode: 2 }, 800)).toBe(800)
    expect(wheelFactor(-100, false)).toBeGreaterThan(1)
    expect(wheelFactor(100, false)).toBeLessThan(1)
    expect(wheelFactor(10_000, false)).toBe(wheelFactor(200, false))
  })
})

const manifest = parseManifest({
  width: 6000,
  height: 4000,
  tileSize: 512,
  overlap: 1,
  format: 'webp',
  minLevel: 9,
  maxLevel: 13,
  levels: [{ level: 9, width: 375, height: 250, columns: 1, rows: 1 }],
  source: 'embedded',
  tileUrl: '/api/assets/a/tiles/{level}/{x}_{y}?v=v1',
})!

describe('deep-zoom tiles', () => {
  it('parses the manifest, filling in levels it does not list', () => {
    expect(manifest.levels.map((l) => [l.level, l.width, l.height, l.columns, l.rows])).toEqual([
      [9, 375, 250, 1, 1],
      [10, 750, 500, 2, 1],
      [11, 1500, 1000, 3, 2],
      [12, 3000, 2000, 6, 4],
      [13, 6000, 4000, 12, 8],
    ])
    expect(manifest.source).toBe('embedded')
    expect(levelGeometry(6000, 4000, 512, 13, 13)).toEqual({ level: 13, width: 6000, height: 4000, columns: 12, rows: 8 })
  })

  it('refuses what is not a manifest', () => {
    expect(parseManifest(null)).toBeNull()
    expect(parseManifest({ ...manifest, tileUrl: 'https://cdn.example/x/{level}' })).toBeNull()
    expect(parseManifest({ ...manifest, minLevel: 14 })).toBeNull()
    expect(parseManifest({ ...manifest, width: -1 })).toBeNull()
  })

  it('picks the smallest level that covers the screen, and full size past it', () => {
    expect(levelFor(manifest, 1200).level).toBe(11)
    expect(levelFor(manifest, 1500).level).toBe(11)
    expect(levelFor(manifest, 1501).level).toBe(12)
    expect(levelFor(manifest, 12_000).level).toBe(13)
  })

  it('places tiles with the overlap on inner edges, as dzsave does', () => {
    const top = manifest.levels[4]!
    expect(tileBounds(manifest, top, 0, 0)).toEqual({ left: 0, top: 0, right: 513, bottom: 513 })
    expect(tileBounds(manifest, top, 1, 1)).toEqual({ left: 511, top: 511, right: 1025, bottom: 1025 })
    expect(tileBounds(manifest, top, 11, 7)).toEqual({ left: 5631, top: 3583, right: 6000, bottom: 4000 })
    expect(tileUrlOf(manifest, { level: 13, x: 3, y: 2 })).toBe('/api/assets/a/tiles/13/3_2?v=v1')
    expect(tileKey({ level: 13, x: 3, y: 2 })).toBe('13/3_2')
  })

  it('lists only the tiles on screen, the middle first', () => {
    const top = manifest.levels[4]!
    const tiles = tilesIn(manifest, top, { left: 1000, top: 500, right: 2200, bottom: 1300 })
    // Columns 1..4, rows 0..2: 12 tiles out of the level's 96.
    expect(tiles).toHaveLength(12)
    expect(tiles[0]).toEqual({ level: 13, x: 3, y: 1 })
    expect(tilesIn(manifest, top, { left: 0, top: 0, right: 0, bottom: 0 })).toEqual([])
  })
})

type Deferred = { resolve: (v: string) => void; reject: (e: unknown) => void; signal: AbortSignal; url: string }

function fakeLoad() {
  const calls: Deferred[] = []
  const load = (url: string, signal: AbortSignal) =>
    new Promise<string>((resolve, reject) => {
      calls.push({ resolve, reject, signal, url })
      signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
    })
  return { calls, load }
}

const req = (n: number) => ({ key: `k${n}`, url: `/t/${n}` })
const flush = () => new Promise((r) => setTimeout(r, 0))

describe('tile loader', () => {
  it('keeps at most `concurrency` requests in flight', async () => {
    const { calls, load } = fakeLoad()
    const loader = new TileLoader<string>({ load, concurrency: 6 })
    loader.want(Array.from({ length: 20 }, (_, i) => req(i)))
    expect(calls).toHaveLength(6)
    calls[0]!.resolve('a')
    await flush()
    expect(calls).toHaveLength(7)
    expect(loader.stats.maxInflight).toBe(6)
    expect(loader.get('k0')).toBe('a')
  })

  it('aborts requests for tiles that left the screen and drops them from the queue', async () => {
    const { calls, load } = fakeLoad()
    const loader = new TileLoader<string>({ load, concurrency: 2 })
    loader.want([req(1), req(2), req(3)])
    expect(calls.map((c) => c.url)).toEqual(['/t/1', '/t/2'])
    loader.want([req(2), req(9)])
    expect(calls[0]!.signal.aborted).toBe(true)
    expect(calls[1]!.signal.aborted).toBe(false)
    expect(calls.map((c) => c.url)).toEqual(['/t/1', '/t/2', '/t/9'])
    expect(loader.stats.aborted).toBe(1)
    await flush()
    // An aborted tile is not a failed one: it is fetched again when it comes back on screen.
    loader.want([req(1)])
    expect(calls.at(-1)!.url).toBe('/t/1')
  })

  it('does not ask again for a tile that failed, and evicts the least recently used', async () => {
    const { calls, load } = fakeLoad()
    const dispose = vi.fn()
    const loader = new TileLoader<string>({ load, concurrency: 4, cacheSize: 2, dispose })
    loader.want([req(1), req(2), req(3), req(4)])
    calls[0]!.reject(new Error('404'))
    calls[1]!.resolve('b')
    calls[2]!.resolve('c')
    await flush()
    loader.get('k2')
    calls[3]!.resolve('d')
    await flush()
    expect(loader.has('k3')).toBe(false)
    expect(dispose).toHaveBeenCalledWith('c')
    expect(loader.has('k2')).toBe(true)
    loader.want([req(1)])
    expect(calls).toHaveLength(4)
    loader.destroy()
    expect(dispose).toHaveBeenCalledWith('b')
  })
})

describe('info formatting', () => {
  it('names where the date came from, the user-edited date included', () => {
    expect(dateSourceKind('exif-no-tz')).toBe('camera')
    expect(dateSourceKind('file-mtime')).toBe('file')
    expect(dateSourceKind('upload-time')).toBe('upload')
    expect(dateSourceKind('user')).toBe('user')
    expect(dateSourceKind(null)).toBe('unknown')
  })

  it('formats exposure, offsets, size and position', () => {
    expect(formatShutter(1 / 250)).toBe('1/250 s')
    expect(formatShutter(2)).toBe('2 s')
    expect(formatAperture(2.8)).toBe('f/2.8')
    expect(formatOffset(330)).toBe('UTC+05:30')
    expect(formatOffset(-180)).toBe('UTC−03:00')
    expect(formatOffset(0)).toBe('UTC')
    expect(megapixels(6000, 4000)).toBe('24.0')
    expect(formatCoordinates(48.8584, -2.2945)).toBe('48.85840° N, 2.29450° W')
    expect(extensionOf('DSC_1.NEF')).toBe('NEF')
  })
})

describe('video keys', () => {
  it('plays, pauses, mutes and seeks', () => {
    const video = { paused: true, ended: false, muted: false, currentTime: 20, duration: 22, play: vi.fn(() => Promise.resolve()), pause: vi.fn() }
    const v = video as unknown as HTMLVideoElement
    const key = (k: string) => videoKey(v, { key: k, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false })
    expect(key(' ')).toBe(true)
    expect(video.play).toHaveBeenCalled()
    video.paused = false
    key('k')
    expect(video.pause).toHaveBeenCalled()
    key('m')
    expect(video.muted).toBe(true)
    key('ArrowLeft')
    expect(video.currentTime).toBe(20 - SEEK_SECONDS)
    key('ArrowRight')
    key('ArrowRight')
    expect(video.currentTime).toBe(22)
    expect(key('x')).toBe(false)
  })
})
