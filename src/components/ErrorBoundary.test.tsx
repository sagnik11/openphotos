import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Link, MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ErrorBoundary, RouteBoundary } from './ErrorBoundary'

let broken = true
function Bomb() {
  if (broken) throw new Error('kaboom')
  return <p>All good</p>
}
const guarded = () => (
  <ErrorBoundary>
    <Bomb />
  </ErrorBoundary>
)

beforeEach(() => {
  broken = true
  vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('error boundary', () => {
  it('shows the recovery screen instead of a blank page', () => {
    render(guarded())
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong')
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy error details' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Go to Photos' })).toHaveAttribute('href', '/')
  })

  it('Try again renders the page again once the problem is gone', async () => {
    render(guarded())
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(screen.getByText('All good')).toBeInTheDocument()
  })

  it('Copy error details puts the message on the clipboard', async () => {
    const user = userEvent.setup()
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue()
    render(guarded())
    await user.click(screen.getByRole('button', { name: 'Copy error details' }))
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining('kaboom'))
    expect(await screen.findByRole('status')).toHaveTextContent('Error details copied')
  })

  it('Reload reloads the page', async () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    render(guarded())
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(reload).toHaveBeenCalled()
  })

  it('a route boundary starts afresh when the path changes', async () => {
    render(
      <MemoryRouter initialEntries={['/a']}>
        <Link to="/b">Elsewhere</Link>
        <RouteBoundary>
          <Bomb />
        </RouteBoundary>
      </MemoryRouter>,
    )
    expect(screen.getByRole('alert')).toBeInTheDocument()
    broken = false
    await userEvent.click(screen.getByRole('link', { name: 'Elsewhere' }))
    expect(screen.getByText('All good')).toBeInTheDocument()
  })
})
