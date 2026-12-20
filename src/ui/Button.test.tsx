import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Button, IconButton } from './Button'
import { VisuallyHidden } from './VisuallyHidden'

describe('Button', () => {
  it('is a real button that does not submit forms by default', () => {
    render(<Button>Save</Button>)
    const button = screen.getByRole('button', { name: 'Save' })
    expect(button).toHaveAttribute('type', 'button')
    expect(button).toHaveClass('btn', 'btn--secondary')
  })

  it.each(['primary', 'secondary', 'ghost', 'danger'] as const)('renders the %s variant', (variant) => {
    render(<Button variant={variant}>Go</Button>)
    expect(screen.getByRole('button')).toHaveClass(`btn--${variant}`)
  })

  it('supports the large size', () => {
    render(
      <Button size="lg" variant="primary">
        Go
      </Button>,
    )
    expect(screen.getByRole('button')).toHaveClass('btn--lg')
  })

  it('calls onClick, and not when disabled', async () => {
    const user = userEvent.setup()
    const onClick = vi.fn()
    const { rerender } = render(<Button onClick={onClick}>Go</Button>)
    await user.click(screen.getByRole('button'))
    expect(onClick).toHaveBeenCalledTimes(1)
    rerender(
      <Button onClick={onClick} disabled>
        Go
      </Button>,
    )
    await user.click(screen.getByRole('button'))
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('activates with Enter and Space', async () => {
    const user = userEvent.setup()
    const onClick = vi.fn()
    render(<Button onClick={onClick}>Go</Button>)
    await user.tab()
    await user.keyboard('{Enter}')
    await user.keyboard(' ')
    expect(onClick).toHaveBeenCalledTimes(2)
  })

  it('passes aria attributes through', () => {
    render(<Button aria-pressed="true">Favorite</Button>)
    expect(screen.getByRole('button', { name: 'Favorite', pressed: true })).toBeInTheDocument()
  })

  it('requires a name for icon-only buttons, in the types', () => {
    // @ts-expect-error an icon-only button without aria-label must not compile
    const missing = <Button iconOnly>x</Button>
    // @ts-expect-error neither may an IconButton
    const missingToo = <IconButton>x</IconButton>
    expect(missing).toBeTruthy()
    expect(missingToo).toBeTruthy()
  })
})

describe('IconButton', () => {
  it('is named by its aria-label', () => {
    render(
      <IconButton aria-label="Close photo">
        <svg aria-hidden="true" />
      </IconButton>,
    )
    const button = screen.getByRole('button', { name: 'Close photo' })
    expect(button).toHaveClass('btn--icon')
  })
})

describe('VisuallyHidden', () => {
  it('keeps text in the accessibility tree with the sr-only class', () => {
    render(
      <button>
        <VisuallyHidden>Search photos</VisuallyHidden>
      </button>,
    )
    expect(screen.getByRole('button', { name: 'Search photos' })).toBeInTheDocument()
    expect(screen.getByText('Search photos')).toHaveClass('sr-only')
  })
})
