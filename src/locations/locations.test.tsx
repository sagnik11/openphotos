import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import type { Place } from '../places/api'
import { rowToPhoto } from '../store/rows'
import type { LibraryStore } from '../store/types'
import { row } from '../test/library'
import { mockServer } from '../test/server'
import { clearDetailCache } from '../viewer/assetDetail'
import { spotName, type DaySuggestion, type NearSuggestion } from './api'
import { DayLocation } from './DayLocation'
import { LocationDialog } from './LocationDialog'
import { useDaySuggestions } from './useDaySuggestions'

// The whole flows run in the browser (e2e/locations.spec.ts). Here: what depends on an answer they do not give.

afterEach(() => {
  vi.restoreAllMocks()
  clearDetailCache()
})

const palolem: Place = {
  id: '111',
  kind: 'city',
  name: 'Palolem',
  customName: null,
  countryCode: 'IN',
  region: { id: '11', name: 'Goa', customName: null },
  country: { id: '1', name: 'India', customName: null },
  lat: 15.01,
  lon: 74.0232,
  radiusM: null,
}
const spot = { lat: 15.0103, lon: 74.0231, place: palolem, personalPlaces: [], assetId: 'x' }
const near: NearSuggestion = { ...spot, seconds: -840 }
const SUGGEST = 'POST /api/assets/location/suggestions'

describe('the name of a suggestion', () => {
  it('is the user’s own place, the gazetteer’s, or the coordinates', () => {
    expect(spotName({ ...spot, personalPlaces: [{ id: 'p', name: 'The hut' }] })).toBe('The hut')
    expect(spotName(spot)).toBe('Palolem, Goa, India')
    expect(spotName(spot, { short: true })).toBe('Palolem')
    expect(spotName({ ...spot, place: null })).toBe('15.01030° N, 74.02310° E')
  })
})

describe('the location dialog', () => {
  const photo = rowToPhoto(row({ id: 'a' }))
  const dialog = (props: Partial<Parameters<typeof LocationDialog>[0]> = {}) => {
    const onApply = vi.fn(async () => {})
    const onClose = vi.fn()
    render(<LocationDialog ids={['a']} photos={[photo]} onApply={onApply} onClose={onClose} {...props} />)
    return { onApply, onClose }
  }

  it('fills in a suggestion and sets it, with its name, only on the button', async () => {
    mockServer({ [SUGGEST]: { body: { suggestions: [near] } }, 'GET /api/assets/a': { body: { id: 'a', locationEdit: null } } })
    const { onApply, onClose } = dialog()
    const same = await screen.findByRole('button', { name: /Palolem, Goa, India/ })
    expect(same).toHaveTextContent('Taken 14 minutes before this photo')
    await userEvent.click(same)
    expect(same).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Latitude')).toHaveValue('15.0103')
    expect(onApply).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Set location' }))
    expect(onApply).toHaveBeenCalledWith({ mode: 'set', lat: 15.0103, lon: 74.0231 }, 'Palolem, Goa, India')
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('forgets the name once the position is another', async () => {
    mockServer({ [SUGGEST]: { body: { suggestions: [near] } } })
    const { onApply } = dialog()
    await userEvent.click(await screen.findByRole('button', { name: /Palolem, Goa, India/ }))
    const lat = screen.getByLabelText('Latitude')
    await userEvent.clear(lat)
    await userEvent.type(lat, '16')
    await userEvent.click(screen.getByRole('button', { name: 'Set location' }))
    expect(onApply).toHaveBeenCalledWith({ mode: 'set', lat: 16, lon: 74.0231 }, null)
  })

  it('asks for a position, and works without suggestions', async () => {
    mockServer({ [SUGGEST]: { status: 500 } })
    const { onApply } = dialog()
    await userEvent.click(screen.getByRole('button', { name: 'Set location' }))
    expect(within(screen.getByRole('alert')).getByRole('link')).toHaveTextContent(/^Choose a position/)
    expect(onApply).not.toHaveBeenCalled()
    expect(screen.queryByRole('heading', { name: 'Same as…' })).not.toBeInTheDocument()
  })

  it('offers to remove and to reset only where there is something to', async () => {
    mockServer({
      [SUGGEST]: { body: { suggestions: [] } },
      'GET /api/assets/a': { body: { id: 'a', locationEdit: null } },
      'GET /api/assets/b': { body: { id: 'b', locationEdit: { original: null } } },
    })
    const first = dialog()
    // Until the detail says otherwise there may be an edit to take back.
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Reset to original' })).not.toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Remove location' })).not.toBeInTheDocument()
    expect(first.onApply).not.toHaveBeenCalled()

    document.body.replaceChildren()
    const located = rowToPhoto(row({ id: 'b', location: { lat: 1, lon: 2 } }))
    const second = dialog({ ids: ['b'], photos: [located] })
    expect(screen.getByLabelText('Longitude')).toHaveValue('2')
    await userEvent.click(await screen.findByRole('button', { name: 'Reset to original' }))
    expect(second.onApply).toHaveBeenCalledWith({ mode: 'reset' }, null)
  })

  it('says why nothing was changed, and stays open', async () => {
    mockServer({ [SUGGEST]: { body: { suggestions: [near] } } })
    const onApply = vi.fn(async () => {
      throw new ApiError({ status: 412, code: 'conflict', message: 'Changed.' })
    })
    const { onClose } = dialog({ onApply })
    await userEvent.click(await screen.findByRole('button', { name: /Palolem, Goa, India/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Set location' }))
    expect(await screen.findByText(/^This photo was changed somewhere else/)).toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })
})

describe('the suggestion of a day', () => {
  const day = (iso: string): DaySuggestion => ({ ...spot, day: iso, count: 3 })

  function setup() {
    let changed = () => {}
    const store = { onStorageChange: (listener: () => void) => ((changed = listener), () => {}) } as unknown as LibraryStore
    const onApply = vi.fn(async () => true)
    const onChoose = vi.fn()
    function Days() {
      const suggestions = useDaySuggestions(store, true)
      return ['2024-02-03', '2024-02-02', '0099-01-01'].map((iso) => (
        <DayLocation key={iso} day={iso} label={iso} count={2} suggestions={suggestions} onApply={onApply} onChoose={onChoose} />
      ))
    }
    render(<Days />)
    return { onApply, onChoose, change: () => changed() }
  }

  it('is asked for once for all days in view, applied on a click, and asked for again when the library changes', async () => {
    let found = [day('2024-02-03')]
    const server = mockServer({ 'POST /api/assets/location/days': () => ({ body: { days: found } }) })
    const { onApply, onChoose, change } = setup()
    const use = await screen.findByRole('button', { name: 'Use Palolem, Goa, India for the 2 photos of 2024-02-03' })
    expect(use).toHaveAttribute('title', '3 other photos of this day were taken around Palolem, Goa, India')
    // A year the server does not take is not asked for, but can be set by hand.
    expect(server.calls.map((c) => c.body)).toEqual([{ days: ['2024-02-03', '2024-02-02'] }])
    expect(screen.getAllByRole('button', { name: /^Set location for/ })).toHaveLength(3)
    expect(onApply).not.toHaveBeenCalled()

    await userEvent.click(use)
    expect(onApply).toHaveBeenCalledWith(found[0])
    // The next day's button has the focus: this day is about to go.
    expect(screen.getByRole('button', { name: 'Set location for the 2 photos of 2024-02-02' })).toHaveFocus()
    await userEvent.keyboard('{Enter}')
    expect(onChoose).toHaveBeenCalledTimes(1)

    found = [day('2024-02-02')]
    act(change)
    expect(await screen.findByRole('button', { name: /^Use Palolem.*2024-02-02$/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Use Palolem.*2024-02-03$/ })).not.toBeInTheDocument()
  })
})
