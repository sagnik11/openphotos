import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { photo, seedLibrary, stored, file, cards, names, setup, fileInput, installFakeIdsAndReader } from './test/helpers'
import { navLink, renderApp } from './test/renderApp'

installFakeIdsAndReader()

describe('albums view', () => {
  it('lists albums with counts and clicking one opens only that album', async () => {
    const user = setup()
    seedLibrary([
      photo({ id: 'a', name: 'One', album: 'Summer' }),
      photo({ id: 'b', name: 'Two', album: 'Summer' }),
      photo({ id: 'c', name: 'Three', album: 'Hikes' }),
    ])
    renderApp()
    await user.click(navLink(/^Albums/))
    expect(screen.getByRole('heading', { level: 1, name: 'Albums' })).toBeInTheDocument()
    expect(cards()).toHaveLength(0) // OP-007: no library dump under the album cards

    await user.click(screen.getByRole('link', { name: /Summer/ }))
    expect(screen.getByRole('heading', { level: 1, name: 'Summer' })).toBeInTheDocument()
    expect(names()).toEqual(['One', 'Two'])
  })
})

describe('viewer', () => {
  beforeEach(() => seedLibrary([photo({ id: 'a', name: 'Alpha', album: 'Summer' }), photo({ id: 'b', name: 'Beta' })]))

  it('opens a dialog for the clicked photo and closes with the Close photo button', async () => {
    const user = setup()
    renderApp()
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
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog')

    await user.click(within(dialog).getByRole('heading', { name: 'Alpha' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    await user.click(dialog)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('favorites from the viewer', async () => {
    const user = setup()
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Favorite' }))
    expect(navLink(/^Favorites/)).toHaveTextContent('1')
    expect(stored().find((p) => p.id === 'a')?.favorite).toBe(true)
    // B17 fixed (OP-006): the viewer derives the photo from the library, so its state is current.
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: true })).toBeInTheDocument()
  })

  it('keeps the Favorite button state in sync when toggled back off', async () => {
    const user = setup()
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: false })).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Favorite' }))
    await user.click(within(dialog).getByRole('button', { name: 'Favorite' }))
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: false })).toBeInTheDocument()
  })

  it('removes the photo from the viewer and closes it', async () => {
    const user = setup()
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open Alpha' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(names()).toEqual(['Beta'])
    expect(screen.getByText('Moved out of your library')).toBeInTheDocument()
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
    renderApp()
    const dialog = await open(user, 'Alpha')
    expect(showModal).toHaveBeenCalledOnce()
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveAccessibleName('Alpha')
  })

  it('Esc closes it and focus returns to the card that opened it', async () => {
    const user = setup()
    renderApp()
    await open(user, 'Beta')
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open Beta' })).toHaveFocus()
  })

  it('a native cancel event (browser Esc) also syncs React state', async () => {
    const user = setup()
    renderApp()
    const dialog = await open(user, 'Alpha')
    act(() => {
      dialog.dispatchEvent(new Event('cancel'))
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('returns focus to the card after the Close button and the backdrop too', async () => {
    const user = setup()
    renderApp()
    let dialog = await open(user, 'Alpha')
    await user.click(within(dialog).getByRole('button', { name: 'Close photo' }))
    expect(screen.getByRole('button', { name: 'Open Alpha' })).toHaveFocus()
    dialog = await open(user, 'Gamma')
    await user.click(dialog)
    expect(screen.getByRole('button', { name: 'Open Gamma' })).toHaveFocus()
  })

  it('arrow keys step through the visible list without wrapping', async () => {
    const user = setup()
    renderApp()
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
    renderApp()
    await open(user, 'Beta')
    await user.keyboard('{End}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Gamma')
    await user.keyboard('{Home}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Alpha')
  })

  it('previous/next buttons navigate and are aria-disabled at the ends', async () => {
    const user = setup()
    renderApp()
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
    renderApp()
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'Summer')
    await open(user, 'Alpha')
    await user.keyboard('{ArrowRight}{ArrowRight}')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Beta')
    await user.keyboard('{Escape}')

    await user.clear(screen.getByRole('textbox', { name: /Search photos/ }))
    await user.click(navLink(/^Favorites/))
    const dialog = await open(user, 'Gamma')
    expect(within(dialog).getByRole('button', { name: 'Previous photo' })).toHaveAttribute('aria-disabled', 'true')
    expect(within(dialog).getByRole('button', { name: 'Next photo' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('favorite state follows the active photo as you navigate', async () => {
    const user = setup()
    renderApp()
    const dialog = await open(user, 'Beta')
    await user.keyboard('{ArrowRight}')
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: true })).toBeInTheDocument()
    await user.keyboard('{ArrowLeft}')
    expect(within(dialog).getByRole('button', { name: 'Favorite', pressed: false })).toBeInTheDocument()
  })

  it('closes the viewer when the active photo is removed', async () => {
    const user = setup()
    renderApp()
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
      renderApp()
      await user.upload(fileInput(), file('one.png', 'image/png'))
      expect(screen.getByText('1 photo added')).toBeInTheDocument()
      await act(() => vi.advanceTimersByTimeAsync(2700))
      expect(screen.queryByText('1 photo added')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })
})
