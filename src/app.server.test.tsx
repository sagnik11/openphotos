import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AssetRow } from './store/api'
import { names, photo, seedLibrary } from './test/helpers'
import { row } from './test/library'
import { renderApp } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'
import { clearDetailCache } from './viewer/assetDetail'

/** IntersectionObserver under test control: `intersect(el, true)` plays the browser's callback. */
class FakeObserver {
  static all: FakeObserver[] = []
  observed = new Set<Element>()
  callback: IntersectionObserverCallback
  options: IntersectionObserverInit
  constructor(callback: IntersectionObserverCallback, options: IntersectionObserverInit = {}) {
    this.callback = callback
    this.options = options
    FakeObserver.all.push(this)
  }
  observe(el: Element) {
    this.observed.add(el)
  }
  unobserve(el: Element) {
    this.observed.delete(el)
  }
  disconnect() {
    this.observed.clear()
  }
  takeRecords() {
    return []
  }
}

function intersect(el: Element, isIntersecting: boolean) {
  act(() => {
    for (const io of FakeObserver.all) {
      if (io.observed.has(el)) {
        io.callback([{ target: el, isIntersecting } as IntersectionObserverEntry], io as unknown as IntersectionObserver)
      }
    }
  })
}

class FakeEventSource {
  static last: FakeEventSource | null = null
  static CLOSED = 2
  readyState = 1
  listeners: Record<string, Array<() => void>> = {}
  url: string
  constructor(url: string) {
    this.url = url
    FakeEventSource.last = this
  }
  addEventListener(type: string, fn: () => void) {
    ;(this.listeners[type] ??= []).push(fn)
  }
  close() {}
  emit(type: string) {
    act(() => {
      for (const fn of this.listeners[type] ?? []) fn()
    })
  }
}

/** n rows, newest first, ids zero-padded so they sort with their position. */
const library = (n: number) =>
  Array.from({ length: n }, (_, i) =>
    row({ id: `p${String(n - i).padStart(4, '0')}`, sortKey: `2024-01-01T00:00:00.${String(n - i).padStart(6, '0')}`, fileName: `IMG_${n - i}.jpg` }),
  )

/** The signed-in server with this library behind /api/assets (pages of `limit`, cursor = last id). */
function serve(rows: AssetRow[], changes: () => AssetRow[] = () => []) {
  return mockServer({
    ...signedInRoutes(),
    'GET /api/library': () => ({ body: { assets: rows.length, favorites: 0, albums: 0, syncToken: '1' } }),
    'GET /api/assets': ({ query }) => {
      const limit = Number(query.get('limit') ?? 100)
      const cursor = query.get('cursor')
      const start = cursor ? rows.findIndex((r) => r.id === cursor) + 1 : 0
      const items = rows.slice(start, start + limit)
      return { body: { items, nextCursor: start + limit < rows.length ? items.at(-1)!.id : null, syncToken: '1' } }
    },
    'GET /api/changes': () => ({
      body: { assets: changes(), removedAssets: [], albums: [], removedAlbums: [], next: '2', more: false },
    }),
  })
}

const tiles = () => [...document.querySelectorAll<HTMLElement>('.photo-thumb')]
const thumbs = () => [...document.querySelectorAll<HTMLImageElement>('.photo-thumb img')]

beforeEach(() => {
  FakeObserver.all = []
  FakeEventSource.last = null
  clearDetailCache()
  vi.stubGlobal('IntersectionObserver', FakeObserver)
  vi.stubGlobal('EventSource', FakeEventSource)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('the server library', () => {
  it('shows each tile placeholder from the list response, and no thumbnail until the tile is near', async () => {
    serve(library(3))
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['IMG_3', 'IMG_2', 'IMG_1']))
    expect(tiles()[0]!.style.backgroundImage).toMatch(/^url\("data:image\/png;base64,/)
    expect(tiles()[0]!.style.backgroundColor).not.toBe('')
    expect(thumbs()).toHaveLength(0)
    const io = FakeObserver.all.find((o) => o.options.rootMargin === '100% 0px 100% 0px')
    expect(io?.observed.size).toBe(3)
  })

  it('loads near tiles six at a time, versioned, and cancels one that scrolled away', async () => {
    serve(library(10))
    renderApp('/')
    await waitFor(() => expect(tiles()).toHaveLength(10))
    for (const tile of tiles()) intersect(tile, true)
    expect(thumbs()).toHaveLength(6)
    expect(thumbs()[0]!.getAttribute('src')).toBe('/api/assets/p0010/thumb?v=t1')
    expect(thumbs()[0]!.getAttribute('decoding')).toBe('async')
    // The second tile leaves the margin before its image arrived: its request is dropped, the next starts.
    intersect(tiles()[1]!, false)
    expect(tiles()[1]!.querySelector('img')).toBeNull()
    expect(thumbs()).toHaveLength(6)
    expect(tiles()[6]!.querySelector('img')).not.toBeNull()
    // One loads: it fades in and frees a slot.
    act(() => thumbs()[0]!.dispatchEvent(new Event('load')))
    expect(thumbs()[0]!.className).toBe('is-loaded')
    expect(tiles()[7]!.querySelector('img')).not.toBeNull()
  })

  // Role queries over a hundred cards are slow in jsdom: count the cards directly.
  const cardCount = () => document.querySelectorAll('.photo-card').length

  it('asks for the next page when the sentinel comes within two screens', { timeout: 30_000 }, async () => {
    const server = serve(library(120))
    renderApp('/')
    await waitFor(() => expect(cardCount()).toBe(100), { timeout: 15_000 })
    const sentinel = screen.getByTestId('grid-sentinel')
    const io = FakeObserver.all.find((o) => o.observed.has(sentinel))!
    expect(io.options.rootMargin).toBe('0px 0px 200% 0px')
    intersect(sentinel, true)
    await waitFor(() => expect(cardCount()).toBe(120), { timeout: 15_000 })
    expect(server.find('GET', '/api/assets').at(-1)!.query.get('cursor')).toBe('p0021')
    expect(screen.queryByTestId('grid-sentinel')).toBeNull()
  })

  it('puts a new upload at the top when the live stream says something changed', async () => {
    let fresh: AssetRow[] = []
    serve(library(2), () => fresh)
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['IMG_2', 'IMG_1']))
    expect(FakeEventSource.last?.url).toBe('/api/events')
    fresh = [row({ id: 'p9999', sortKey: '2030-01-01T00:00:00.000000', fileName: 'Fresh.jpg' })]
    FakeEventSource.last!.emit('change')
    await waitFor(() => expect(names()).toEqual(['Fresh', 'IMG_2', 'IMG_1']))
  })

  it('shows a RAW+JPEG pair as one tile with a RAW badge', async () => {
    serve([
      row({
        id: 'p0001',
        fileName: 'DSC_1.JPG',
        pair: { id: 'r1', fileName: 'DSC_1.NEF', mime: 'image/x-nikon-nef', isRaw: true, original: 'o' },
      }),
    ])
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['DSC_1']))
    expect(screen.getAllByText('RAW')).toHaveLength(1)
    // The viewer offers both originals.
    await userEvent.click(screen.getByRole('button', { name: /^Open DSC_1\b/ }))
    const viewer = await screen.findByRole('dialog', { name: 'DSC_1' })
    expect(within(viewer).getByRole('link', { name: 'Download JPEG' })).toHaveAttribute('href', '/api/assets/p0001/original?download=1')
    expect(within(viewer).getByRole('link', { name: 'Download RAW' })).toHaveAttribute('href', '/api/assets/r1/original?download=1')
    expect(within(viewer).getByRole('img', { name: 'DSC_1' })).toHaveAttribute('src', '/api/assets/p0001/preview?v=p1')
  })

  it('plays a video once it is ready, and says when it is still being prepared', async () => {
    serve([
      row({ id: 'v2', kind: 'video', mime: 'video/mp4', fileName: 'ready.mp4', durationMs: 65_000, videoStatus: 'ready', variants: { original: 'o', thumb: 't', poster: 'pp', video: 'vv' } }),
      row({ id: 'v1', kind: 'video', mime: 'video/mp4', fileName: 'busy.mov', videoStatus: 'pending', variants: { original: 'o', thumb: 't' } }),
    ])
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['ready', 'busy']))
    expect(screen.getByText('1:05')).toBeInTheDocument()
    expect(screen.getByText('Preparing…')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^Open ready\b/ }))
    const viewer = await screen.findByRole('dialog', { name: 'ready' })
    const video = viewer.querySelector('video')!
    expect(video).toHaveAttribute('src', '/api/assets/v2/video?v=vv')
    expect(video).toHaveAttribute('poster', '/api/assets/v2/poster?v=pp')
    expect(within(viewer).getByRole('link', { name: 'Download original' })).toHaveAttribute('href', '/api/assets/v2/original?download=1')
    await userEvent.click(within(viewer).getByRole('button', { name: 'Next photo' }))
    const next = await screen.findByRole('dialog', { name: 'busy' })
    expect(next.querySelector('video')).toBeNull()
    expect(within(next).getByText(/^The server is still preparing this video/)).toBeInTheDocument()
  })

  it('viewer info panel (OP-039): the file, the date and its source, camera and exposure, albums, and a slot for Edit date', async () => {
    const photoRow = row({
      id: 'p0001',
      fileName: 'DSC_0042.JPG',
      width: 6000,
      height: 4000,
      takenAt: { local: '2024-03-01T10:05:00', tzOffsetMin: 330, source: 'exif' },
      variants: { original: 'o', thumb: 't', preview: 'p1', tiles: 'z1' },
    })
    const server = serve([photoRow])
    server.routes['GET /api/assets/p0001'] = {
      body: {
        id: 'p0001',
        fileName: 'DSC_0042.JPG',
        mime: 'image/jpeg',
        kind: 'photo',
        isRaw: false,
        pairedWith: null,
        bytes: 12_500_000,
        width: 6000,
        height: 4000,
        durationMs: null,
        previewStatus: 'ready',
        previewSource: 'image',
        variants: {},
        row: photoRow,
        metadata: {
          cameraMake: 'Nikon',
          cameraModel: 'Z 8',
          lens: 'NIKKOR Z 24-70mm f/2.8 S',
          exposureTimeS: 0.004,
          fNumber: 2.8,
          iso: 400,
          focalLengthMm: 50,
          focalLength35mm: 50,
          latitude: 48.8584,
          longitude: 2.2945,
          altitude: null,
        },
        albums: [{ id: 'al1', name: 'Paris' }],
      },
    }
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['DSC_0042']))
    await userEvent.click(screen.getByRole('button', { name: /^Open DSC_0042\b/ }))
    const viewer = await screen.findByRole('dialog', { name: 'DSC_0042' })
    // Opening shows the preview, never the original; the tile manifest waits for a zoom past the preview.
    expect(within(viewer).getByRole('img', { name: 'DSC_0042' })).toHaveAttribute('src', '/api/assets/p0001/preview?v=p1')
    expect(server.calls.some((c) => c.path.includes('/original') || c.path.includes('/tiles/'))).toBe(false)

    expect(within(viewer).queryByRole('region', { name: 'Info' })).toBeNull()
    await userEvent.keyboard('i')
    const panel = await within(viewer).findByRole('region', { name: 'Info' })
    await within(panel).findByText('Nikon Z 8')
    expect(within(panel).getByText('DSC_0042.JPG')).toBeInTheDocument()
    expect(within(panel).getByText('From the camera (EXIF)')).toBeInTheDocument()
    expect(within(panel).getByText('Time zone UTC+05:30')).toBeInTheDocument()
    expect(within(panel).getByText('NIKKOR Z 24-70mm f/2.8 S')).toBeInTheDocument()
    expect(within(panel).getByText('f/2.8')).toBeInTheDocument()
    expect(within(panel).getByText('1/250 s')).toBeInTheDocument()
    expect(within(panel).getByText('ISO 400')).toBeInTheDocument()
    expect(within(panel).getByText('6,000 × 4,000 (24.0 MP)')).toBeInTheDocument()
    expect(within(panel).getByText('48.85840° N, 2.29450° E')).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: 'Paris' })).toHaveAttribute('href', '/albums/al1')
    expect(panel.querySelector('[data-slot="edit-date"]')).not.toBeNull()
    // `i` again closes it, and the choice is remembered for the next photo.
    await userEvent.keyboard('i')
    expect(within(viewer).queryByRole('region', { name: 'Info' })).toBeNull()
    expect(localStorage.getItem('openphotos.viewer.info')).toBe('0')
  })

  it('viewer: a user-edited date says so, and an older server without the detail still shows the row', async () => {
    serve([row({ id: 'p0001', fileName: 'scan.jpg', takenAt: { local: '1987-06-01T12:00:00', tzOffsetMin: null, source: 'user' } })])
    localStorage.setItem('openphotos.viewer.info', '1')
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['scan']))
    await userEvent.click(screen.getByRole('button', { name: 'Open scan' }))
    const viewer = await screen.findByRole('dialog', { name: 'scan' })
    const panel = within(viewer).getByRole('region', { name: 'Info' })
    // The detail is a 404 here: the panel keeps what the listing row says.
    expect(within(panel).getByText('scan.jpg')).toBeInTheDocument()
    expect(within(panel).getByText('400 × 300 (0.1 MP)')).toBeInTheDocument()
    expect(within(panel).getByText('image/jpeg')).toBeInTheDocument()
    expect(within(panel).getByText('Edited by you')).toBeInTheDocument()
    expect(within(panel).getByText('Time zone unknown')).toBeInTheDocument()
  })

  it('viewer: a RAW+JPEG pair switches between the JPEG and the RAW’s own preview, and says which RAW picture is shown', async () => {
    serve([
      row({
        id: 'p0001',
        fileName: 'DSC_1.JPG',
        pair: { id: 'r1', fileName: 'DSC_1.NEF', mime: 'image/x-nikon-nef', isRaw: true, original: 'o' },
      }),
    ]).routes['GET /api/assets/r1'] = {
      body: {
        id: 'r1',
        fileName: 'DSC_1.NEF',
        mime: 'image/x-nikon-nef',
        kind: 'photo',
        isRaw: true,
        pairedWith: 'p0001',
        bytes: 45_000_000,
        width: 8256,
        height: 5504,
        previewSource: 'embedded',
        variants: { preview: { etag: '"x"', size: 1, mime: 'image/webp', version: 'rp' } },
        row: row({ id: 'r1', fileName: 'DSC_1.NEF', isRaw: true }),
      },
    }
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['DSC_1']))
    await userEvent.click(screen.getByRole('button', { name: /^Open DSC_1\b/ }))
    const viewer = await screen.findByRole('dialog', { name: 'DSC_1' })
    expect(within(viewer).getByText('RAW', { selector: '.lightbox-badge' })).toBeInTheDocument()
    const toggle = await within(viewer).findByRole('radiogroup', { name: 'File shown' })
    expect(within(toggle).getByRole('radio', { name: 'JPEG' })).toHaveAttribute('aria-checked', 'true')
    await userEvent.click(within(toggle).getByRole('radio', { name: 'RAW' }))
    await waitFor(() => expect(within(viewer).getByRole('img', { name: 'DSC_1' })).toHaveAttribute('src', '/api/assets/r1/preview?v=rp'))
    expect(within(viewer).getByText('Viewing: the camera’s embedded JPEG')).toBeInTheDocument()
    // Both downloads stay.
    expect(within(viewer).getByRole('link', { name: 'Download RAW' })).toBeInTheDocument()
    expect(within(viewer).getByRole('link', { name: 'Download JPEG' })).toBeInTheDocument()
  })

  it('viewer: Space plays a video, and stepping is announced with the position', async () => {
    serve([
      row({ id: 'v2', kind: 'video', mime: 'video/mp4', fileName: 'ready.mp4', videoStatus: 'ready', variants: { original: 'o', thumb: 't', poster: 'pp', video: 'vv' } }),
      row({ id: 'p0001', fileName: 'still.jpg' }),
    ])
    const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    renderApp('/')
    await waitFor(() => expect(names()).toEqual(['ready', 'still']))
    await userEvent.click(screen.getByRole('button', { name: /^Open ready\b/ }))
    const viewer = await screen.findByRole('dialog', { name: 'ready' })
    const video = viewer.querySelector('video')!
    expect(video).not.toHaveAttribute('autoplay')
    video.focus()
    await userEvent.keyboard(' ')
    expect(play).toHaveBeenCalledOnce()
    // Arrows seek while the video has focus, rather than stepping.
    await userEvent.keyboard('{ArrowRight}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('ready')
    within(viewer).getByRole('button', { name: 'Close photo' }).focus()
    await userEvent.keyboard('{ArrowRight}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('still')
    expect(viewer.querySelector('[aria-live="polite"]')).toHaveTextContent('still, 2 of 2')
  })

  it('says a photo is still processing instead of showing a broken image', async () => {
    serve([row({ id: 'p0001', previewStatus: 'pending', variants: { original: 'o' } })])
    renderApp('/')
    await screen.findByText('Processing…')
    expect(document.querySelectorAll('.photo-card img')).toHaveLength(0)
  })

  it('offers once to upload a 0.1.0 library kept in this browser', async () => {
    seedLibrary([photo({ id: '1', name: 'Harbor' }), photo({ id: '2', name: 'Tram' })])
    serve([])
    const { unmount } = renderApp('/')
    const offer = await screen.findByRole('region', { name: 'Photos saved in this browser' })
    expect(offer).toHaveTextContent('This browser holds 2 photos from before you used a server.')
    await userEvent.click(screen.getByRole('button', { name: 'Not now' }))
    expect(screen.queryByRole('region', { name: 'Photos saved in this browser' })).toBeNull()
    unmount()
    renderApp('/')
    await screen.findByRole('heading', { name: 'Photos' })
    expect(screen.queryByRole('region', { name: 'Photos saved in this browser' })).toBeNull()
  })
})
