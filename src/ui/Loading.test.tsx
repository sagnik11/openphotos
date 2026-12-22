import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Loading, LoadFailed } from './Loading'

describe('Loading', () => {
  beforeEach(() => void vi.useFakeTimers())
  afterEach(() => void vi.useRealTimers())

  it('waits a moment before it speaks, and says when it takes long', () => {
    render(<Loading label="Loading your albums…" shape="cards" />)
    const status = screen.getByRole('status')
    expect(status).toBeEmptyDOMElement()
    act(() => void vi.advanceTimersByTime(300))
    expect(status).toHaveTextContent(/^Loading your albums…$/)
    act(() => void vi.advanceTimersByTime(8_000))
    expect(status).toHaveTextContent('Loading your albums… This is taking longer than usual.')
  })

  it('hides the skeleton from assistive technology, and is no live region when something else speaks', () => {
    const { container } = render(<Loading label="Loading photos…" shape="timeline" quiet />)
    expect(container.querySelector('.loading__picture')).toHaveAttribute('aria-hidden', 'true')
    expect(screen.queryByRole('status')).toBeNull()
  })
})

it('LoadFailed says what did not load and offers to try again', () => {
  const onRetry = vi.fn()
  render(<LoadFailed message="Your albums could not be loaded." onRetry={onRetry} />)
  expect(screen.getByRole('alert')).toHaveTextContent('Your albums could not be loaded.')
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(onRetry).toHaveBeenCalled()
})
