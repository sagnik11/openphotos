import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { parseFilters, type FilterState } from '../filters/model'
import { FilterBar } from './FilterBar'

const stateOf = (search: string) => parseFilters(new URLSearchParams(search)).state

it('shows a tapped box at once while the address has not followed, and then what the address says', async () => {
  const onChange = vi.fn<(next: FilterState) => void>()
  const bar = (state: FilterState) => <FilterBar state={state} onChange={onChange} facets={{ data: null, busy: false, error: false }} count={null} uploaders={false} />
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
