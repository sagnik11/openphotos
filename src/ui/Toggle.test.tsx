import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { Toggle } from './Toggle'

function Harness({ onChange = () => {} }: { onChange?: (v: boolean) => void }) {
  const [on, setOn] = useState(false)
  return (
    <Toggle
      label="Smart search"
      checked={on}
      onChange={(v) => {
        setOn(v)
        onChange(v)
      }}
    />
  )
}

describe('Toggle', () => {
  it('is a switch with a name and a state', () => {
    render(<Harness />)
    expect(screen.getByRole('switch', { name: 'Smart search', checked: false })).toBeInTheDocument()
  })

  it('toggles on click, Space and Enter', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    const toggle = screen.getByRole('switch')
    await user.click(toggle)
    expect(toggle).toBeChecked()
    await user.keyboard(' ')
    expect(toggle).not.toBeChecked()
    await user.keyboard('{Enter}')
    expect(toggle).toBeChecked()
    expect(onChange.mock.calls.map(([v]) => v)).toEqual([true, false, true])
  })

  it('does nothing when disabled', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<Toggle label="Faces" checked={false} onChange={onChange} disabled />)
    await user.click(screen.getByRole('switch'))
    expect(onChange).not.toHaveBeenCalled()
  })

  it('can hide the label visually and keep the name', () => {
    render(<Toggle label="Faces" hideLabel checked onChange={() => {}} />)
    expect(screen.getByRole('switch', { name: 'Faces' })).toBeChecked()
    expect(screen.getByText('Faces')).toHaveClass('sr-only')
  })
})
