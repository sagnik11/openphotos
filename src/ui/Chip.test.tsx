import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Chip } from './Chip'

describe('Chip', () => {
  it('shows its label and has no button when it cannot be removed', () => {
    render(<Chip label="Place: Goa" />)
    expect(screen.getByText('Place: Goa')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('has a remove button named after the chip', async () => {
    const user = userEvent.setup()
    const onRemove = vi.fn()
    render(<Chip label="Place: Goa" onRemove={onRemove} />)
    await user.click(screen.getByRole('button', { name: 'Remove Place: Goa' }))
    expect(onRemove).toHaveBeenCalledTimes(1)
  })

  it('removes from the keyboard', async () => {
    const user = userEvent.setup()
    const onRemove = vi.fn()
    render(<Chip label="2023" onRemove={onRemove} />)
    await user.tab()
    expect(screen.getByRole('button', { name: 'Remove 2023' })).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(onRemove).toHaveBeenCalledTimes(1)
  })
})
