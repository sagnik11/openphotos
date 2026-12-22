import { screen, waitFor, within, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { navLink, renderApp } from './test/renderApp'
import { readFiles, summarize } from './upload/addFiles'

// OP-007: honest counts, quota guard, search shortcut, file share, albums view, copy.

const KEY = 'openphotos.library'
// 1x1 transparent PNG
const PNG = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
const seed = (id: string, name: string, album = 'Imports') => ({
  id, name, url: PNG, createdAt: 1, favorite: false, album,
})
const seedLibrary = (items: ReturnType<typeof seed>[]) => localStorage.setItem(KEY, JSON.stringify(items))
const file = (name: string, type: string) => new File(['x'], name, { type, lastModified: 1_700_000_000_000 })
const fileInput = () => document.querySelector<HTMLInputElement>('input[type=file]')!
const cards = () => screen.queryAllByRole('button', { name: /^Open / })
const names = () => cards().map((b) => b.getAttribute('aria-label')?.replace('Open ', ''))
const setup = () => userEvent.setup({ applyAccept: false })

/** Reads resolve in reverse order, to prove insertion does not depend on callback timing. */
class SlowFirstReader {
  static n = 0
  result: string | null = null
  onload: (() => void) | null = null
  readAsDataURL(f: File) {
    this.result = `data:${f.type};base64,${f.name}`
    setTimeout(() => this.onload?.(), Math.max(0, 30 - 10 * SlowFirstReader.n++))
  }
}

let uuid = 0
beforeEach(() => {
  uuid = 0
  SlowFirstReader.n = 0
  vi.stubGlobal('FileReader', SlowFirstReader)
  vi.spyOn(crypto, 'randomUUID').mockImplementation(() => `id-${++uuid}` as `${string}-${string}-${string}-${string}-${string}`)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('adding files (B7, B18)', () => {
  it('inserts in selection order even when reads finish out of order', async () => {
    const user = setup()
    renderApp()
    await user.upload(fileInput(), [file('a.png', 'image/png'), file('b.png', 'image/png'), file('c.png', 'image/png')])
    await screen.findByText('3 photos added')
    expect(names()).toEqual(['a', 'b', 'c'])
  })

  it('reports skipped files with a reason', async () => {
    const user = setup()
    renderApp()
    const files = [file('a.png', 'image/png'), ...Array.from({ length: 3 }, (_, i) => file(`n${i}.txt`, 'text/plain'))]
    await user.upload(fileInput(), files)
    expect(await screen.findByText('1 photo added, 3 skipped (not images)')).toBeInTheDocument()
  })

  it('says so when nothing could be added', async () => {
    const user = setup()
    renderApp()
    await user.upload(fileInput(), file('n.txt', 'text/plain'))
    expect(await screen.findByText('No photos added, 1 skipped (not an image)')).toBeInTheDocument()
    expect(cards()).toHaveLength(0)
  })

  it('resets the input so the same file can be chosen again', async () => {
    const user = setup()
    renderApp()
    const f = file('same.png', 'image/png')
    await user.upload(fileInput(), f)
    await screen.findByText('1 photo added')
    expect(fileInput().value).toBe('')
    await user.upload(fileInput(), f)
    await waitFor(() => expect(cards()).toHaveLength(2))
  })

  it('says that videos need a server when there is none', async () => {
    const video = new File(['x'], 'C0001.MOV') // the type is often missing for a camera's files
    expect(summarize(await readFiles([video]))).toBe(
      'No photos added, 1 skipped (a video). This library is kept in this browser only and nothing is sent to a server. Videos need an OpenPhotos server',
    )
  })

  it('readFiles marks unreadable files and summarize mixes reasons', async () => {
    class Failing {
      error = new Error('boom')
      onerror: (() => void) | null = null
      readAsDataURL() { queueMicrotask(() => this.onerror?.()) }
    }
    vi.stubGlobal('FileReader', Failing)
    const res = await readFiles([file('a.png', 'image/png'), file('t.txt', 'text/plain')])
    expect(res.photos).toHaveLength(0)
    expect(res.skipped.map((s) => s.reason)).toEqual(['unreadable', 'not-image'])
    expect(summarize(res)).toBe('No photos added, 2 skipped (1 could not be read, 1 not an image)')
  })
})

describe('quota guard (OP-007)', () => {
  it('shows a persistent alert saying what was not saved and keeps the photos in memory', async () => {
    const user = setup()
    renderApp()
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    await user.upload(fileInput(), file('big.png', 'image/png'))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/Not saved: your library of 1 photo/)
    expect(alert).toHaveTextContent(/storage is full/)
    expect(cards()).toHaveLength(1)
  })

  it('reports other failures too and clears the alert once saving works', async () => {
    const user = setup()
    seedLibrary([seed('a', 'Alpha')])
    renderApp()
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied')
    })
    await user.click(screen.getByRole('button', { name: 'Add to favorites' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/browser refused to save/)
    spy.mockRestore()
    await user.click(screen.getByRole('button', { name: /favorites/ }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  })
})

describe('search shortcut (B8)', () => {
  const platform = (p: string) => vi.spyOn(navigator, 'platform', 'get').mockReturnValue(p)
  const search = () => screen.getByRole('textbox', { name: /Search photos/ })

  it('Ctrl+K focuses search on Windows/Linux and the hint says Ctrl', () => {
    platform('Win32')
    renderApp()
    expect(screen.getByText('Ctrl K')).toBeInTheDocument()
    fireEvent.keyDown(document.body, { key: 'k', ctrlKey: true })
    expect(search()).toHaveFocus()
  })

  it('⌘K focuses search on macOS and the hint says ⌘', () => {
    platform('MacIntel')
    renderApp()
    expect(screen.getByText('⌘ K')).toBeInTheDocument()
    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })
    expect(search()).toHaveFocus()
  })

  it('"/" focuses search unless focus is already in an input', async () => {
    platform('Win32')
    const user = setup()
    renderApp()
    await user.keyboard('/')
    expect(search()).toHaveFocus()
    expect(search()).toHaveValue('') // the slash was not typed into the field
    await user.keyboard('a/b')
    expect(search()).toHaveValue('a/b')
  })

  it('"/" does not steal focus from the file input or other fields', () => {
    renderApp()
    fileInput().focus()
    fireEvent.keyDown(fileInput(), { key: '/' })
    expect(search()).not.toHaveFocus()
  })
})

describe('share (B5)', () => {
  const nav = (props: Record<string, unknown>) =>
    Object.entries(props).forEach(([k, v]) => Object.defineProperty(navigator, k, { value: v, configurable: true }))
  const openShare = async (user: ReturnType<typeof setup>) => {
    seedLibrary([seed('a', 'Alpha')])
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Share' }))
  }
  afterEach(() => {
    delete (navigator as unknown as Record<string, unknown>).share
    delete (navigator as unknown as Record<string, unknown>).canShare
  })

  it('shares the image file when canShare allows files', async () => {
    const share = vi.fn().mockResolvedValue(undefined)
    nav({ share, canShare: vi.fn().mockReturnValue(true) })
    await openShare(setup())
    expect(share).toHaveBeenCalledOnce()
    const arg = share.mock.calls[0][0]
    expect(arg.files).toHaveLength(1)
    expect(arg.files[0]).toBeInstanceOf(File)
    expect(arg.files[0].name).toBe('Alpha.png')
    expect(arg.files[0].type).toBe('image/png')
    expect(arg.url).toBeUndefined()
  })

  it('downloads via a blob: URL, revokes it and never copies a data URL when canShare is false', async () => {
    const share = vi.fn()
    nav({ share, canShare: vi.fn().mockReturnValue(false) })
    const write = vi.fn()
    nav({ clipboard: { writeText: write } })
    const create = vi.fn().mockReturnValue('blob:mock')
    const revoke = vi.fn()
    URL.createObjectURL = create
    URL.revokeObjectURL = revoke
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const timer = vi.spyOn(globalThis, 'setTimeout')
    await openShare(setup())
    expect(share).not.toHaveBeenCalled()
    expect(write).not.toHaveBeenCalled()
    expect(create).toHaveBeenCalledOnce()
    expect(create.mock.calls[0][0]).toBeInstanceOf(Blob)
    const anchor = click.mock.contexts[0] as HTMLAnchorElement
    expect(anchor?.getAttribute('href')).toBe('blob:mock')
    expect(anchor?.download).toBe('Alpha.png')
    // Revoked later, not synchronously: revoking at once can cancel the download.
    expect(revoke).not.toHaveBeenCalled()
    const later = timer.mock.calls.find(([, ms]) => ms === 30_000)
    expect(later).toBeDefined()
    ;(later![0] as () => void)()
    expect(revoke).toHaveBeenCalledWith('blob:mock')
    timer.mockRestore()
    expect(await screen.findByText('Saved Alpha to your downloads')).toBeInTheDocument()
    expect(screen.queryByText('Photo link copied')).not.toBeInTheDocument()
  })

  it('downloads when canShare is missing entirely', async () => {
    nav({ share: vi.fn() })
    URL.createObjectURL = vi.fn().mockReturnValue('blob:x')
    URL.revokeObjectURL = vi.fn()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await openShare(setup())
    expect(await screen.findByText('Saved Alpha to your downloads')).toBeInTheDocument()
  })

  it('stays quiet when the user cancels the share sheet', async () => {
    nav({
      share: vi.fn().mockRejectedValue(new DOMException('cancelled', 'AbortError')),
      canShare: vi.fn().mockReturnValue(true),
    })
    await openShare(setup())
    await waitFor(() => expect(navigator.share).toHaveBeenCalled())
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })
})

describe('albums view (B2)', () => {
  const lib = () =>
    seedLibrary([seed('a', 'One', 'Summer'), seed('b', 'Two', 'Summer'), seed('c', 'Three', 'Hikes')])

  it('shows only album cards, then one album’s photos, then back', async () => {
    const user = setup()
    lib()
    renderApp()
    await user.click(navLink(/^Albums/))
    expect(screen.getByText('2 albums')).toBeInTheDocument()
    expect(cards()).toHaveLength(0)
    expect(screen.queryByRole('heading', { name: 'Your library is quiet' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('link', { name: /Summer/ }))
    expect(screen.getByRole('heading', { level: 1, name: 'Summer' })).toBeInTheDocument()
    expect(names()).toEqual(['One', 'Two'])
    expect(screen.getByText('2 photos')).toBeInTheDocument()

    await user.click(screen.getByRole('link', { name: /All albums/ }))
    expect(cards()).toHaveLength(0)
    expect(screen.getByRole('heading', { level: 1, name: 'Albums' })).toBeInTheDocument()
  })

  it('the viewer steps only through the opened album', async () => {
    const user = setup()
    lib()
    renderApp()
    await user.click(navLink(/^Albums/))
    await user.click(screen.getByRole('link', { name: /Hikes/ }))
    expect(names()).toEqual(['Three'])
  })
})

describe('copy (B21)', () => {
  it('says photos, not memories', () => {
    seedLibrary([seed('a', 'One')])
    renderApp()
    expect(screen.getByText('1 photo')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/memor/i)
    expect(document.body).not.toHaveTextContent(/upload/i)
  })
})
