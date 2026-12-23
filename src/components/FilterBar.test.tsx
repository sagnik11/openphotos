import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import type { FacetsAnswer, FacetsState } from '../filters/facets'
import { parseFilters, type FilterState } from '../filters/model'
import { FilterBar } from './FilterBar'

const stateOf = (search: string) => parseFilters(new URLSearchParams(search)).state

it('shows a tapped box at once while the address has not followed, and then what the address says', async () => {
  const onChange = vi.fn<(next: FilterState) => void>()
  const bar = (state: FilterState) => <FilterBar state={state} onChange={onChange} facets={{ data: null, busy: false, error: false, retry: () => {} }} count={null} uploaders={false} />
  const first = stateOf('')
  const { rerender } = render(bar(first))
  await userEvent.click(screen.getByRole('button', { name: 'Type' }))
  const video = screen.getByRole('checkbox', { name: 'Video' })
  const screenshot = screen.getByRole('checkbox', { name: 'Screenshot' })

  // Two quick taps: the address (the `state` given) has not changed for either.
  await userEvent.click(video)
  expect(video).toBeChecked()
  await userEvent.click(screenshot)
  expect(video).toBeChecked()
  expect(screenshot).toBeChecked()
  expect(onChange.mock.lastCall![0].kinds).toEqual(['video', 'screenshot'])

  // Then it does, and Back takes it back.
  rerender(bar(stateOf('type=video,screenshot')))
  expect(video).toBeChecked()
  expect(screenshot).toBeChecked()
  rerender(bar(stateOf('')))
  expect(video).not.toBeChecked()
  expect(screenshot).not.toBeChecked()
})

it('says the counts are on their way, that there is nothing only once they are in, and offers to ask again', async () => {
  const retry = vi.fn()
  const state = stateOf('')
  const bar = (over: Partial<FacetsState>) => (
    <FilterBar state={state} onChange={() => {}} facets={{ data: null, busy: false, error: false, retry, ...over }} count={null} uploaders={false} />
  )
  const { rerender } = render(bar({ busy: true }))
  await userEvent.click(screen.getByRole('button', { name: 'Lens' }))
  expect(screen.getByText('Loading the choices…')).toBeInTheDocument()
  expect(screen.queryByText('Nothing to choose from yet.')).toBeNull()

  rerender(bar({ error: true }))
  expect(screen.getByRole('alert')).toHaveTextContent('The choices didn’t load.')
  expect(screen.queryByText('Nothing to choose from yet.')).toBeNull()
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(retry).toHaveBeenCalledTimes(1)

  const none = { date: { years: [] }, kind: [], cameraMake: [], cameraModel: [], lens: [], location: { withLocation: 0, withoutLocation: 0 }, fileType: [], orientation: [], favorite: 0, album: [], uploadedBy: [] }
  rerender(bar({ data: { facets: none } as unknown as FacetsAnswer }))
  expect(within(screen.getByRole('dialog', { name: 'Lens' })).getByText('Nothing to choose from yet.')).toBeInTheDocument()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.queryByText('Loading the choices…')).toBeNull()
})
