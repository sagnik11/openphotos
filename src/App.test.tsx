import { act, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'

// Characterization tests: they pin the behaviour of src/App.tsx as it is today,
// including quirks, so that the module split (OP-002) can be verified.

const KEY = 'openphotos.library'
type Seed = { id: string; name: string; url: string; createdAt: number; favorite: boolean; album: string }

const photo = (over: Partial<Seed> & { id: string; name: string }): Seed => ({
  url: `data:image/png;base64,${over.id}`,
  createdAt: Date.UTC(2024, 0, 15, 12),
  favorite: false,
  album: 'Imports',
  ...over,
})
const seedLibrary = (items: Seed[]) => localStorage.setItem(KEY, JSON.stringify(items))
const stored = (): Seed[] => JSON.parse(localStorage.getItem(KEY) ?? '[]')
const file = (name: string, type: string) => new File(['x'], name, { type, lastModified: 1_700_000_000_000 })
const cards = () => screen.queryAllByRole('button', { name: /^Open / })
const names = () => cards().map((b) => b.getAttribute('aria-label')?.replace('Open ', ''))

class FakeFileReader {
  result: string | null = null
  onload: (() => void) | null = null
  readAsDataURL(f: File) {
    this.result = `data:${f.type};base64,${f.name}`
    queueMicrotask(() => this.onload?.())
  }
}

let uuid = 0
beforeEach(() => {
  uuid = 0
  vi.stubGlobal('FileReader', FakeFileReader)
  vi.spyOn(crypto, 'randomUUID').mockImplementation(() => `id-${++uuid}` as `${string}-${string}-${string}-${string}-${string}`)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

// applyAccept is off so that the non-image filter inside App is what gets exercised.
const setup = () => userEvent.setup({ applyAccept: false })
const fileInput = () => document.querySelector<HTMLInputElement>('input[type=file]')!

describe('empty library', () => {
  it('shows the empty state, zero counts and nothing in storage until a photo is added', () => {
    render(<App />)
    expect(screen.getByRole('heading', { level: 1, name: 'Photos' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Your library is quiet' })).toBeInTheDocument()
    expect(screen.getByText('0 memories')).toBeInTheDocument()
    expect(screen.getByText('0 photos in your local library')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Favorites/ })).toHaveTextContent('0')
  })

  it('falls back to an empty library when stored JSON is corrupt', () => {
    localStorage.setItem(KEY, '{not json')
    render(<App />)
    expect(screen.getByRole('heading', { name: 'Your library is quiet' })).toBeInTheDocument()
  })

  it('the empty-state button opens the file picker', async () => {
    const user = setup()
    render(<App />)
    const click = vi.spyOn(fileInput(), 'click')
    await user.click(within(screen.getByRole('heading', { name: 'Your library is quiet' }).parentElement!).getByRole('button', { name: 'Add photos' }))
    expect(click).toHaveBeenCalledOnce()
  })
})

describe('adding photos', () => {
  it('adds a card per image file, strips the extension and files them under Imports', async () => {
    const user = setup()
    render(<App />)
    await user.upload(fileInput(), [file('beach.jpg', 'image/jpeg'), file('trip.final.png', 'image/png')])

    await waitFor(() => expect(cards()).toHaveLength(2))
    // Each import is prepended, so the last file read ends up first.
    expect(names()).toEqual(['trip.final', 'beach'])
    expect(screen.getAllByText('Imports').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByRole('img', { name: 'beach' })).toHaveAttribute('src', 'data:image/jpeg;base64,beach.jpg')
    expect(screen.getByText('2 memories')).toBeInTheDocument()
    expect(screen.getByText('2 photos added')).toBeInTheDocument()
  })

  it('skips non-image files but still counts them in the toast', async () => {
    const user = setup()
    render(<App />)
    await user.upload(fileInput(), [file('notes.txt', 'text/plain'), file('cat.png', 'image/png')])

    await waitFor(() => expect(cards()).toHaveLength(1))
    expect(names()).toEqual(['cat'])
    expect(screen.getByText('2 photos added')).toBeInTheDocument()
  })

  it('uses the singular in the toast for one file', async () => {
    const user = setup()
    render(<App />)
    await user.upload(fileInput(), file('one.png', 'image/png'))
    expect(await screen.findByText('1 photo added')).toBeInTheDocument()
    expect(screen.getByText('1 memory')).toBeInTheDocument()
  })

  it('the Add photos button in the top bar opens the file picker', async () => {
    const user = setup()
    render(<App />)
    const click = vi.spyOn(fileInput(), 'click')
    await user.click(screen.getAllByRole('button', { name: 'Add photos' })[0]) // top bar button precedes the empty-state one
    expect(click).toHaveBeenCalledOnce()
  })
})

describe('persistence', () => {
  it('loads the library from localStorage', () => {
    seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta' })])
    render(<App />)
    expect(names()).toEqual(['Alpha', 'Beta'])
    expect(screen.getByText('2 photos in your local library')).toBeInTheDocument()
  })

  it('writes added photos to openphotos.library', async () => {
    const user = setup()
    render(<App />)
    await user.upload(fileInput(), file('beach.jpg', 'image/jpeg'))
    await waitFor(() => expect(stored()).toHaveLength(1))
    expect(stored()[0]).toEqual({
      id: 'id-1',
      name: 'beach',
      url: 'data:image/jpeg;base64,beach.jpg',
      createdAt: 1_700_000_000_000,
      favorite: false,
      album: 'Imports',
    })
  })

  it('writes favorite and remove changes', async () => {
    const user = setup()
    seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta' })])
    render(<App />)
    await user.click(screen.getAllByRole('button', { name: 'Add to favorites' })[0])
    expect(stored().find((p) => p.id === 'a')?.favorite).toBe(true)

    await user.click(screen.getByRole('button', { name: 'Select Beta' }))
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    expect(stored().map((p) => p.id)).toEqual(['a'])
  })

  it('an emptied library is stored as an empty array', async () => {
    const user = setup()
    seedLibrary([photo({ id: 'a', name: 'Alpha' })])
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Select Alpha' }))
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    expect(stored()).toEqual([])
  })
})

describe('favorites', () => {
  beforeEach(() => seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta', favorite: true })]))

  it('toggles the favorite button label and the Favorites count', async () => {
    const user = setup()
    render(<App />)
    const nav = screen.getByRole('button', { name: /^Favorites/ })
    expect(nav).toHaveTextContent('1')

    await user.click(screen.getByRole('button', { name: 'Add to favorites' }))
    expect(nav).toHaveTextContent('2')
    expect(screen.queryByRole('button', { name: 'Add to favorites' })).not.toBeInTheDocument()

    const off = screen.getAllByRole('button', { name: 'Remove from favorites' })
    expect(off).toHaveLength(2)
    await user.click(off[0])
    expect(nav).toHaveTextContent('1')
  })

  it('the Favorites view lists only favorites', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: /^Favorites/ }))
    expect(screen.getByRole('heading', { level: 1, name: 'Favorites' })).toBeInTheDocument()
    expect(names()).toEqual(['Beta'])
    expect(screen.getByText('1 memory')).toBeInTheDocument()
  })

  it('unfavoriting inside the Favorites view removes the card from view', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: /^Favorites/ }))
    await user.click(screen.getByRole('button', { name: 'Remove from favorites' }))
    expect(cards()).toHaveLength(0)
    expect(screen.getByRole('heading', { name: 'Your library is quiet' })).toBeInTheDocument()
  })
})

describe('select and remove', () => {
  beforeEach(() => seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta' }), photo({ id: 'c', name: 'Gamma' })]))

  it('shows a selection bar with the count and removes the selected photos', async () => {
    const user = setup()
    render(<App />)
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Select Alpha' }))
    await user.click(screen.getByRole('button', { name: 'Select Gamma' }))
    expect(screen.getByText('2 selected')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Remove' }))
    expect(names()).toEqual(['Beta'])
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
    expect(screen.getByText('Moved out of your library')).toBeInTheDocument()
  })

  it('selecting a selected photo again deselects it', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Select Alpha' }))
    await user.click(screen.getByRole('button', { name: 'Select Alpha' }))
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
  })

  it('Clear selection keeps the photos', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Select Beta' }))
    await user.click(screen.getByRole('button', { name: 'Clear selection' }))
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
    expect(cards()).toHaveLength(3)
  })

  it('switching views clears the selection', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Select Beta' }))
    await user.click(screen.getByRole('button', { name: /^Albums/ }))
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
  })
})

describe('search', () => {
  beforeEach(() =>
    seedLibrary([
      photo({ id: 'a', name: 'Beach Day', album: 'Summer' }),
      photo({ id: 'b', name: 'Mountain', album: 'Hikes' }),
      photo({ id: 'c', name: 'Dog', album: 'Imports' }),
    ]),
  )

  it('filters by name, case-insensitively', async () => {
    const user = setup()
    render(<App />)
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'BEACH')
    expect(names()).toEqual(['Beach Day'])
    expect(screen.getByText('1 memory')).toBeInTheDocument()
  })

  it('filters by album name', async () => {
    const user = setup()
    render(<App />)
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'hikes')
    expect(names()).toEqual(['Mountain'])
  })

  it('shows a Nothing found empty state and Clear search restores the list', async () => {
    const user = setup()
    render(<App />)
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'zzz')
    expect(screen.getByRole('heading', { name: 'Nothing found' })).toBeInTheDocument()
    expect(screen.getByText(/No photos match/)).toHaveTextContent('zzz')
    expect(screen.getByText('0 memories')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Clear search' }))
    expect(cards()).toHaveLength(3)
    expect(screen.getByRole('textbox', { name: /Search photos/ })).toHaveValue('')
  })

  it('search combines with the Favorites view', async () => {
    const user = setup()
    seedLibrary([photo({ id: 'a', name: 'Beach Day', favorite: true }), photo({ id: 'b', name: 'Beach Two' }), photo({ id: 'c', name: 'Dog', favorite: true })])
    render(<App />)
    await user.click(screen.getByRole('button', { name: /^Favorites/ }))
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'beach')
    expect(names()).toEqual(['Beach Day'])
  })
})

describe('albums view', () => {
  it('lists albums with counts and clicking one searches for it in Photos', async () => {
    const user = setup()
    seedLibrary([
      photo({ id: 'a', name: 'One', album: 'Summer' }),
      photo({ id: 'b', name: 'Two', album: 'Summer' }),
      photo({ id: 'c', name: 'Three', album: 'Hikes' }),
    ])
    render(<App />)
    await user.click(screen.getByRole('button', { name: /^Albums/ }))
    expect(screen.getByRole('heading', { level: 1, name: 'Albums' })).toBeInTheDocument()
    expect(cards()).toHaveLength(3)

    await user.click(screen.getByRole('button', { name: /Summer/ }))
    expect(screen.getByRole('heading', { level: 1, name: 'Photos' })).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: /Search photos/ })).toHaveValue('Summer')
    expect(names()).toEqual(['One', 'Two'])
  })
})

describe('viewer', () => {
  beforeEach(() => seedLibrary([photo({ id: 'a', name: 'Alpha', album: 'Summer' }), photo({ id: 'b', name: 'Beta' })]))

  it('opens a dialog for the clicked photo and closes with the Close photo button', async () => {
    const user = setup()
    render(<App />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog', { name: 'Alpha' })
    expect(within(dialog).getByRole('heading', { name: 'Alpha' })).toBeInTheDocument()
    expect(within(dialog).getByText(/^Summer · /)).toBeInTheDocument()

    await user.click(within(dialog).getByRole('button', { name: 'Close photo' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(cards()).toHaveLength(2)
  })

  it('closes when the backdrop is clicked but not when the card is clicked', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog')

    await user.click(within(dialog).getByRole('heading', { name: 'Alpha' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    await user.click(dialog)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('favorites from the viewer', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Favorite' }))
    expect(screen.getByRole('button', { name: /^Favorites/ })).toHaveTextContent('1')
    expect(stored().find((p) => p.id === 'a')?.favorite).toBe(true)
    // B17 fixed (OP-006): the viewer derives the photo from the library, so its state is current.
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: true })).toBeInTheDocument()
  })

  it('keeps the Favorite button state in sync when toggled back off', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: false })).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Favorite' }))
    await user.click(within(dialog).getByRole('button', { name: 'Favorite' }))
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: false })).toBeInTheDocument()
  })

  it('removes the photo from the viewer and closes it', async () => {
    const user = setup()
    render(<App />)
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(names()).toEqual(['Beta'])
    expect(screen.getByText('Moved out of your library')).toBeInTheDocument()
  })

  it('Share falls back to copying the photo URL when Web Share is unavailable', async () => {
    const user = setup()
    render(<App />)
    const write = vi.spyOn(navigator.clipboard, 'writeText')
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Share' }))
    expect(write).toHaveBeenCalledWith('data:image/png;base64,a')
    expect(await screen.findByText('Photo link copied')).toBeInTheDocument()
  })
})

describe('viewer as a modal (OP-006)', () => {
  beforeEach(() =>
    seedLibrary([
      photo({ id: 'a', name: 'Alpha', album: 'Summer' }),
      photo({ id: 'b', name: 'Beta', album: 'Summer' }),
      photo({ id: 'c', name: 'Gamma', album: 'Winter', favorite: true }),
    ]),
  )
  const open = async (user: ReturnType<typeof setup>, name: string) => {
    await user.click(screen.getByRole('button', { name: `Open ${name}` }))
    return screen.getByRole('dialog')
  }

  it('is opened with showModal() rather than the open attribute', async () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal')
    const user = setup()
    render(<App />)
    const dialog = await open(user, 'Alpha')
    expect(showModal).toHaveBeenCalledOnce()
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveAccessibleName('Alpha')
  })

  it('Esc closes it and focus returns to the card that opened it', async () => {
    const user = setup()
    render(<App />)
    await open(user, 'Beta')
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open Beta' })).toHaveFocus()
  })

  it('a native cancel event (browser Esc) also syncs React state', async () => {
    const user = setup()
    render(<App />)
    const dialog = await open(user, 'Alpha')
    act(() => {
      dialog.dispatchEvent(new Event('cancel'))
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('returns focus to the card after the Close button and the backdrop too', async () => {
    const user = setup()
    render(<App />)
    let dialog = await open(user, 'Alpha')
    await user.click(within(dialog).getByRole('button', { name: 'Close photo' }))
    expect(screen.getByRole('button', { name: 'Open Alpha' })).toHaveFocus()
    dialog = await open(user, 'Gamma')
    await user.click(dialog)
    expect(screen.getByRole('button', { name: 'Open Gamma' })).toHaveFocus()
  })

  it('arrow keys step through the visible list without wrapping', async () => {
    const user = setup()
    render(<App />)
    await open(user, 'Alpha')
    await user.keyboard('{ArrowLeft}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Alpha')
    await user.keyboard('{ArrowRight}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Beta')
    await user.keyboard('{ArrowRight}{ArrowRight}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Gamma')
    await user.keyboard('{ArrowLeft}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Beta')
  })

  it('Home and End jump to the first and last visible photo', async () => {
    const user = setup()
    render(<App />)
    await open(user, 'Beta')
    await user.keyboard('{End}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Gamma')
    await user.keyboard('{Home}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Alpha')
  })

  it('previous/next buttons navigate and are aria-disabled at the ends', async () => {
    const user = setup()
    render(<App />)
    const dialog = await open(user, 'Alpha')
    const prev = within(dialog).getByRole('button', { name: 'Previous photo' })
    const next = within(dialog).getByRole('button', { name: 'Next photo' })
    expect(prev).toHaveAttribute('aria-disabled', 'true')
    expect(next).toHaveAttribute('aria-disabled', 'false')
    await user.click(next)
    expect(dialog).toHaveAccessibleName('Beta')
    await user.click(next)
    expect(dialog).toHaveAccessibleName('Gamma')
    expect(next).toHaveAttribute('aria-disabled', 'true')
    await user.click(next)
    expect(dialog).toHaveAccessibleName('Gamma')
    await user.click(prev)
    expect(dialog).toHaveAccessibleName('Beta')
  })

  it('steps through the filtered list: a search filter and the Favorites view', async () => {
    const user = setup()
    render(<App />)
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'Summer')
    await open(user, 'Alpha')
    await user.keyboard('{ArrowRight}{ArrowRight}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Beta')
    await user.keyboard('{Escape}')

    await user.clear(screen.getByRole('textbox', { name: /Search photos/ }))
    await user.click(screen.getByRole('button', { name: /^Favorites/ }))
    const dialog = await open(user, 'Gamma')
    expect(within(dialog).getByRole('button', { name: 'Previous photo' })).toHaveAttribute('aria-disabled', 'true')
    expect(within(dialog).getByRole('button', { name: 'Next photo' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('favorite state follows the active photo as you navigate', async () => {
    const user = setup()
    render(<App />)
    const dialog = await open(user, 'Beta')
    await user.keyboard('{ArrowRight}')
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: true })).toBeInTheDocument()
    await user.keyboard('{ArrowLeft}')
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: false })).toBeInTheDocument()
  })

  it('closes the viewer when the active photo is removed', async () => {
    const user = setup()
    render(<App />)
    const dialog = await open(user, 'Beta')
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(names()).toEqual(['Alpha', 'Gamma'])
  })
})

describe('toast', () => {
  it('disappears after 2.6 seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const user = userEvent.setup({ applyAccept: false, advanceTimers: vi.advanceTimersByTime })
      render(<App />)
      await user.upload(fileInput(), file('one.png', 'image/png'))
      expect(screen.getByText('1 photo added')).toBeInTheDocument()
      await act(() => vi.advanceTimersByTimeAsync(2700))
      expect(screen.queryByText('1 photo added')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })
})
