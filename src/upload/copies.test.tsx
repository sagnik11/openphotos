import { act, cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { UploadAnnouncer, UploadPanel } from '../components/UploadPanel'
import type { LibraryStore } from '../store/types'
import type { Photo } from '../types'
import { UploadEngine, type UploadSnapshot } from './engine'
import { WholeTransport } from './fakes'
import type { Hasher } from './hasher'
import { MemoryQueueStore } from './queueStore'
import { TransportError, type CreateRequest } from './transport'
import { useUploads, type UploadActions, type Uploads } from './useUploads'

// The mix-up this is about: 260 files were chosen, 44 of them exact copies of others under another number, and the
// library showed 216. The panel has to say which files are copies, and its numbers have to add up to 260.

/** img_158 to img_201 have the same bytes as img_111 to img_154. */
const contentOf = (n: number) => (n >= 158 && n <= 201 ? n - 47 : n)
const contents = new WeakMap<File, string>()
const image = (name: string, content: string) => {
  // Without a type there is no thumbnail of the file itself: jsdom cannot make one.
  const file = new File([content], name, { lastModified: 1 })
  contents.set(file, content)
  return file
}
const chosen = () => Array.from({ length: 260 }, (_, i) => image(`img_${i + 1}.JPG`, `photo ${contentOf(i + 1)}`))

/** The library's rule: the same bytes are one photo, named as the first file was. */
class Library extends WholeTransport {
  readonly byHash = new Map<string, { id: string; name: string }>()
  readonly trashed = new Set<string>()
  readonly refuse = new Set<string>()

  override async sendWhole(request: CreateRequest) {
    if (this.refuse.has(request.fileName)) throw new TransportError('http', { status: 422, code: 'rejected' })
    const sha = request.sha256!
    const known = this.byHash.get(sha)
    if (known) return { assetId: known.id, duplicate: true, restored: this.trashed.delete(known.id) }
    const id = `asset of ${request.fileName}`
    this.byHash.set(sha, { id, name: request.fileName })
    return { assetId: id, duplicate: false }
  }

  override async check(hashes: string[]) {
    return Object.fromEntries(
      hashes.flatMap((h) => {
        const known = this.byHash.get(h)
        return known && !this.trashed.has(known.id) ? [[h, known.id]] : []
      }),
    )
  }
}

const byContent: Hasher = {
  hash: async (file) => {
    const text = contents.get(file)!
    return { sha256: `sha ${text}`, fingerprint: text }
  },
}

/** The rows the page has, and what it asked the server for. */
class Rows {
  readonly rows = new Map<string, Photo>()
  readonly asked: string[][] = []
  readonly gone = new Set<string>()
  onChange = () => {}
  private readonly library: Library
  constructor(library: Library) {
    this.library = library
  }
  photo = (id: string) => this.rows.get(id)
  photoState = (id: string): ReturnType<LibraryStore['photoState']> =>
    this.rows.has(id) ? 'ready' : this.gone.has(id) ? 'missing' : 'unknown'
  loadPhotos = async (ids: readonly string[]) => {
    this.asked.push([...ids])
    const wanted = new Set(ids)
    for (const { id, name } of this.library.byHash.values()) {
      if (!wanted.has(id) || this.gone.has(id)) continue
      this.rows.set(id, { id, server: { fileName: name, thumbUrl: `/thumb/${id}`, thumbSrcSet: null } } as unknown as Photo)
    }
    this.onChange()
  }
}

function setup(library: Library, kept?: UploadEngine) {
  const rows = new Rows(library)
  const engine = kept ?? new UploadEngine({
    transport: library,
    hasher: byContent,
    store: new MemoryQueueStore(),
    options: { checkBatchMs: 5, ahead: 24, maxFiles: 6 },
    online: true,
  })
  const makeEngine = () => engine
  let uploads!: Uploads
  function Page() {
    uploads = useUploads(true, makeEngine)
    const { search } = useLocation()
    return (
      <>
        <output data-testid="address">{search}</output>
        <UploadAnnouncer snapshot={uploads.snapshot} notice={uploads.notice} left={uploads.left} />
        <UploadPanel
          snapshot={uploads.snapshot}
          notice={uploads.notice}
          left={uploads.left}
          actions={uploads.actions!}
          library={rows}
          onDismissNotice={uploads.dismissNotice}
          onSelectFiles={() => {}}
        />
      </>
    )
  }
  const page = () => (
    <MemoryRouter>
      <Page />
    </MemoryRouter>
  )
  const view = render(page())
  rows.onChange = () => act(() => view.rerender(page()))
  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
  return {
    rows,
    wait,
    engine,
    uploads: () => uploads,
    add: async (files: File[]) => {
      act(() => uploads.addFiles(files))
      await wait(5000)
    },
    summary: () => document.querySelector('.upload-panel__heading p')?.textContent,
    said: () => screen.getByTestId('upload-live').textContent,
    row: (name: string) => [...document.querySelectorAll('.upload-row__name')].find((e) => e.textContent === name)!.closest('li')!,
  }
}

/** The first number of a summary is the total, the others what became of the files. */
const adds = (text: string | null | undefined) => {
  const [total, ...parts] = (text ?? '').match(/\d+/g)!.map(Number)
  return { total, sum: parts.reduce((a, b) => a + b, 0) }
}

// Hundreds of files, each drawn at every step: slow in jsdom on a busy machine.
vi.setConfig({ testTimeout: 60_000 })

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('260 files, 44 of them copies of others', () => {
  it('says so on the first upload, and that they were there before when they are chosen again', async () => {
    const page = setup(new Library())
    await page.add(chosen())
    expect(page.summary()).toBe('260 files: 216 uploaded, 44 exact copies of other photos')
    expect(adds(page.summary())).toEqual({ total: 260, sum: 260 })
    expect(page.said()).toContain('Uploads finished: 216 uploaded, 44 exact copies of other photos')
    expect(within(page.row('img_158.JPG')).getByRole('link', { name: 'Same as img_111.JPG' })).toBeInTheDocument()

    // The list was not cleared: every file is counted once more.
    await page.add(chosen())
    expect(page.summary()).toBe('520 files: 216 uploaded, 216 already in your library, 88 exact copies of other photos')
    expect(adds(page.summary())).toEqual({ total: 520, sum: 520 })
  })

  it('says so on a second upload after a reload, and asks for the names in one request', async () => {
    const library = new Library()
    await setup(library).add(chosen())
    cleanup()

    const page = setup(library)
    await page.add(chosen())
    expect(page.summary()).toBe('260 files: 216 already in your library, 44 exact copies of other photos')
    expect(adds(page.summary())).toEqual({ total: 260, sum: 260 })
    expect(page.said()).toContain('44 exact copies of other photos, 216 already in your library')
    expect(page.rows.asked).toHaveLength(1)
    expect(new Set(page.rows.asked[0]).size).toBe(216)

    const copy = within(page.row('img_158.JPG')).getByRole('link', { name: 'Same as img_111.JPG' })
    expect(copy.querySelector('img')).toHaveAttribute('src', '/thumb/asset of img_111.JPG')
    const same = within(page.row('img_111.JPG')).getByRole('link', { name: 'Already in your library: open img_111.JPG' })
    expect(same).toHaveTextContent('Already in your library')
    act(() => copy.click())
    expect(screen.getByTestId('address')).toHaveTextContent('?open=asset+of+img_111.JPG')
  })
})

describe('the numbers add up to the files chosen', () => {
  it('with skipped, failed, restored and removed files among them', async () => {
    const library = new Library()
    const page = setup(library)
    await page.add([image('old.jpg', 'old'), image('trashed.jpg', 'trashed')])
    act(() => page.uploads().actions!.clearFinished())
    library.trashed.add('asset of trashed.jpg')
    library.refuse.add('bad.jpg').add('worse.jpg')
    await page.add([
      image('new.jpg', 'new'),
      image('new copy.jpg', 'new'),
      image('old.jpg', 'old'),
      image('trashed.jpg', 'trashed'),
      image('trashed copy.jpg', 'trashed'),
      image('bad.jpg', 'bad'),
      image('worse.jpg', 'worse'),
      image('notes.txt', 'text'),
      image('new.xmp', 'side file'),
      image('empty.jpg', ''),
    ])
    expect(page.summary()).toBe(
      '10 files: 1 uploaded, 1 back from the Trash, 1 already in your library, 2 exact copies of other photos, 2 failed, 3 skipped',
    )
    act(() => page.uploads().actions!.cancel(page.engine.getSnapshot().items.find((i) => i.name === 'worse.jpg')!.id))
    expect(page.summary()).toMatch(/^10 files: .*, 1 failed, 3 skipped, 1 taken off the list$/)
    // Dismissing the names of the skipped files does not make them uncounted.
    act(() => page.uploads().dismissNotice())
    expect(page.summary()).toMatch(/^10 files: .* 3 skipped/)
  })

  it('with files that were taken off while they waited', async () => {
    const page = setup(new Library())
    await page.add([image('a.jpg', 'a')])
    act(() => page.uploads().addFiles([image('b.jpg', 'b'), image('c.jpg', 'c'), image('late.jpg', '')]))
    act(() => page.uploads().actions!.cancelAll())
    await page.wait(5000)
    expect(page.summary()).toBe('4 files: 1 uploaded, 3 taken off the list')
  })

  it('also when only skipped and removed files are left, and names no total while a file is paused', async () => {
    const library = new Library()
    library.holdWhole = true
    const page = setup(library)
    act(() => page.uploads().addFiles([image('a.jpg', 'a'), image('notes.txt', 'text')]))
    const id = page.engine.getSnapshot().items[0].id
    act(() => page.uploads().actions!.pause(id))
    expect(page.summary()).toBe('1 skipped')
    act(() => page.uploads().actions!.cancel(id))
    expect(page.summary()).toBe('2 files: 1 skipped, 1 taken off the list')
  })

  it('keeps the skipped files counted when the page is drawn anew around the same uploads', async () => {
    const first = setup(new Library())
    await first.add([image('a.jpg', 'a'), image('notes.txt', 'text')])
    cleanup()
    const again = setup(new Library(), first.engine)
    expect(again.summary()).toBe('2 files: 1 uploaded, 1 skipped')
  })
})

describe('the photo a file matches', () => {
  it('is not a link when it is gone, and keeps "Back from the Trash"', async () => {
    const library = new Library()
    await setup(library).add([image('a.jpg', 'a'), image('b.jpg', 'b')])
    cleanup()
    library.trashed.add('asset of b.jpg')
    const page = setup(library)
    page.rows.gone.add('asset of a.jpg')
    await page.add([image('other name.jpg', 'a'), image('b.jpg', 'b')])
    expect(within(page.row('other name.jpg')).getByText('Already in your library')).toBeInTheDocument()
    expect(within(page.row('b.jpg')).getByText('Back from the Trash')).toBeInTheDocument()
    expect(screen.queryByRole('link')).toBeNull()
  })
})

describe('a list of 10,000 files', () => {
  it('draws the rows near the top, and asks for the names around them alone', async () => {
    const near: Array<() => void> = []
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(call: (entries: Array<{ isIntersecting: boolean }>) => void) {
          near.push(() => call([{ isIntersecting: true }]))
        }
        observe() {}
        disconnect() {}
      },
    )
    try {
      const library = new Library()
      const engine = new UploadEngine({ transport: library, hasher: byContent, store: new MemoryQueueStore(), options: { ahead: 0 }, online: false })
      engine.add(Array.from({ length: 10_000 }, (_, i) => image(`again_${i}.jpg`, String(i))))
      const waiting = engine.getSnapshot()
      const snapshot: UploadSnapshot = {
        items: waiting.items.map((item, i) => ({ ...item, state: 'duplicate', assetId: `asset ${i}` })),
        summary: { ...waiting.summary, queued: 0, active: 0, busy: false, duplicate: 10_000 },
      }
      for (let i = 0; i < 10_000; i++) library.byHash.set(`sha ${i}`, { id: `asset ${i}`, name: `img_${i}.jpg` })
      const rows = new Rows(library)
      const panel = () => (
        <MemoryRouter>
          <UploadPanel snapshot={snapshot} notice={null} actions={{} as UploadActions} library={rows} onDismissNotice={() => {}} onSelectFiles={() => {}} />
        </MemoryRouter>
      )
      const view = render(panel())
      rows.onChange = () => act(() => view.rerender(panel()))
      await act(() => vi.advanceTimersByTimeAsync(100))

      const drawn = () => document.querySelectorAll('.upload-row')
      expect(drawn()).toHaveLength(100)
      expect(drawn()[0]).toHaveAttribute('aria-setsize', '10000')
      expect(drawn()[99]).toHaveTextContent('Same as img_99.jpg')
      expect(rows.asked.map((ids) => ids.length)).toEqual([500])

      // Scrolling draws the next ones. Their names are known already, those far down are not.
      act(() => near[0]())
      expect(drawn()).toHaveLength(200)
      expect(drawn()[199]).toHaveTextContent('Same as img_199.jpg')
      act(() => near[50]())
      await act(() => vi.advanceTimersByTimeAsync(100))
      expect(drawn()).toHaveLength(300)
      expect(drawn()[299]).toHaveTextContent('Same as img_5199.jpg')
      expect(rows.asked).toHaveLength(2)

      // The store lets go of rows when it has thousands: the list keeps the names, and does not ask again.
      rows.rows.clear()
      rows.onChange()
      await act(() => vi.advanceTimersByTimeAsync(100))
      expect(drawn()[0]).toHaveTextContent('Same as img_0.jpg')
      expect(rows.asked).toHaveLength(2)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
