import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Menu, type MenuItem } from './Menu'
import { Popover } from './Popover'

function setup(overrides: Partial<MenuItem>[] = []) {
  const onSelect = [vi.fn(), vi.fn(), vi.fn()]
  const items: MenuItem[] = [
    { id: 'rename', label: 'Rename', onSelect: onSelect[0], ...overrides[0] },
    { id: 'move', label: 'Move', onSelect: onSelect[1], ...overrides[1] },
    { id: 'delete', label: 'Delete', onSelect: onSelect[2], danger: true, ...overrides[2] },
  ]
  render(
    <>
      <Menu label="Actions" items={items} />
      <button>Outside</button>
    </>,
  )
  return { onSelect, trigger: screen.getByRole('button', { name: 'Actions' }) }
}

describe('Menu', () => {
  it('is closed at first and the trigger says it opens a menu', () => {
    const { trigger } = setup()
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu')
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('opens on click, names the menu by its trigger and focuses the first item', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    expect(trigger).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('menu', { name: 'Actions' })).toBeInTheDocument()
    expect(screen.getAllByRole('menuitem')).toHaveLength(3)
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toHaveFocus()
  })

  it('moves with the arrow keys, wrapping, and with Home and End', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    await user.keyboard('{ArrowDown}')
    expect(screen.getByRole('menuitem', { name: 'Move' })).toHaveFocus()
    await user.keyboard('{ArrowDown}{ArrowDown}')
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toHaveFocus()
    await user.keyboard('{ArrowUp}')
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus()
    await user.keyboard('{Home}')
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toHaveFocus()
    await user.keyboard('{End}')
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus()
  })

  it('keeps one tab stop that follows the focused item (roving tabindex)', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    await user.keyboard('{ArrowDown}')
    expect(screen.getByRole('menuitem', { name: 'Move' })).toHaveAttribute('tabindex', '0')
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toHaveAttribute('tabindex', '-1')
  })

  it('opens from the keyboard: ArrowDown to the first item, ArrowUp to the last', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    trigger.focus()
    await user.keyboard('{ArrowUp}')
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus()
    await user.keyboard('{Escape}')
    expect(trigger).toHaveFocus()
    await user.keyboard('{ArrowDown}')
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toHaveFocus()
  })

  it('jumps to an item by its first letter', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    await user.keyboard('d')
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus()
  })

  it('Esc closes it and returns focus to the trigger', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('closes on a click outside', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    await user.click(screen.getByRole('button', { name: 'Outside' }))
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('closes when Tab moves focus out', async () => {
    const user = userEvent.setup()
    const { trigger } = setup()
    await user.click(trigger)
    await user.tab()
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('selects with Enter, closes and returns focus', async () => {
    const user = userEvent.setup()
    const { trigger, onSelect } = setup()
    await user.click(trigger)
    await user.keyboard('{ArrowDown}{Enter}')
    expect(onSelect[1]).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('skips disabled items', async () => {
    const user = userEvent.setup()
    const { trigger } = setup([{}, { disabled: true }])
    await user.click(trigger)
    await user.keyboard('{ArrowDown}')
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toHaveFocus()
  })

  it('supports a hidden label with an icon-only trigger and checkable items', async () => {
    const user = userEvent.setup()
    render(
      <Menu
        label="Sort"
        hideLabel
        icon={<svg aria-hidden="true" />}
        items={[
          { id: 'date', label: 'Date', checked: true, onSelect: () => {} },
          { id: 'name', label: 'Name', checked: false, onSelect: () => {} },
        ]}
      />,
    )
    await user.click(screen.getByRole('button', { name: 'Sort' }))
    expect(screen.getByRole('menuitemradio', { name: 'Date', checked: true })).toBeInTheDocument()
    expect(screen.getByRole('menuitemradio', { name: 'Name', checked: false })).toBeInTheDocument()
  })
})

describe('Popover', () => {
  it('shows free-form content in a dialog panel and closes on Esc without closing what contains it', async () => {
    const user = userEvent.setup()
    const outer = vi.fn()
    render(
      <div onKeyDown={outer}>
        <Popover
          label="Date filter"
          trigger={(p) => (
            <button type="button" {...p}>
              Date
            </button>
          )}
        >
          <input aria-label="Year" />
        </Popover>
      </div>,
    )
    const trigger = screen.getByRole('button', { name: 'Date' })
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')
    await user.click(trigger)
    expect(screen.getByRole('dialog', { name: 'Date filter' })).toBeInTheDocument()
    await user.click(screen.getByLabelText('Year'))
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
    expect(outer).not.toHaveBeenCalled()
  })
})
