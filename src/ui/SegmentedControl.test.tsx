import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { SegmentedControl } from './SegmentedControl'

const options = [
  { value: 'justified', label: 'Timeline' },
  { value: 'list', label: 'List' },
  { value: 'bento', label: 'Bento' },
] as const
type View = (typeof options)[number]['value']

function Harness({ initial = 'justified', onChange = () => {} }: { initial?: View; onChange?: (v: View) => void }) {
  const [value, setValue] = useState<View>(initial)
  return (
    <SegmentedControl
      aria-label="View"
      options={[...options]}
      value={value}
      onChange={(v) => {
        setValue(v)
        onChange(v)
      }}
    />
  )
}

describe('SegmentedControl', () => {
  it('is a named radiogroup with one checked radio', () => {
    render(<Harness initial="list" />)
    expect(screen.getByRole('radiogroup', { name: 'View' })).toBeInTheDocument()
    expect(screen.getAllByRole('radio')).toHaveLength(3)
    expect(screen.getByRole('radio', { name: 'List' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'Timeline' })).not.toBeChecked()
  })

  it('has one tab stop: the checked radio', () => {
    render(<Harness initial="list" />)
    expect(screen.getByRole('radio', { name: 'List' })).toHaveAttribute('tabindex', '0')
    expect(screen.getByRole('radio', { name: 'Timeline' })).toHaveAttribute('tabindex', '-1')
    expect(screen.getByRole('radio', { name: 'Bento' })).toHaveAttribute('tabindex', '-1')
  })

  it('selects on click', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await user.click(screen.getByRole('radio', { name: 'Bento' }))
    expect(onChange).toHaveBeenCalledWith('bento')
    expect(screen.getByRole('radio', { name: 'Bento' })).toBeChecked()
  })

  it('moves selection and focus with the arrow keys, wrapping at the ends', async () => {
    const user = userEvent.setup()
    render(<Harness />)
    await user.tab()
    expect(screen.getByRole('radio', { name: 'Timeline' })).toHaveFocus()
    await user.keyboard('{ArrowRight}')
    expect(screen.getByRole('radio', { name: 'List' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'List' })).toHaveFocus()
    await user.keyboard('{ArrowDown}')
    expect(screen.getByRole('radio', { name: 'Bento' })).toHaveFocus()
    await user.keyboard('{ArrowRight}')
    expect(screen.getByRole('radio', { name: 'Timeline' })).toHaveFocus()
    await user.keyboard('{ArrowLeft}')
    expect(screen.getByRole('radio', { name: 'Bento' })).toBeChecked()
    await user.keyboard('{ArrowUp}')
    expect(screen.getByRole('radio', { name: 'List' })).toBeChecked()
  })

  it('jumps with Home and End', async () => {
    const user = userEvent.setup()
    render(<Harness initial="list" />)
    await user.tab()
    await user.keyboard('{End}')
    expect(screen.getByRole('radio', { name: 'Bento' })).toBeChecked()
    await user.keyboard('{Home}')
    expect(screen.getByRole('radio', { name: 'Timeline' })).toBeChecked()
  })

  it('keeps labels for assistive technology when hidden', () => {
    render(<SegmentedControl aria-label="View" hideLabels options={[...options]} value="list" onChange={() => {}} />)
    expect(screen.getByRole('radio', { name: 'List' })).toBeInTheDocument()
    expect(screen.getByText('List')).toHaveClass('sr-only')
  })
})
