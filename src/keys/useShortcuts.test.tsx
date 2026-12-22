import { render } from '@testing-library/react'
import { useLayoutEffect } from 'react'
import { expect, it, vi } from 'vitest'
import { useShortcuts } from './useShortcuts'

it('a key pressed the moment a change is on screen gets the handler of what is on screen', () => {
  const pressed = vi.fn()
  function Page({ shown }: { shown: string }) {
    useShortcuts({ favorite: () => pressed(shown) })
    // Runs when the change is in the page, before React's later effects: the earliest a key can come.
    useLayoutEffect(() => {
      if (shown === 'new') document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 's', bubbles: true }))
    }, [shown])
    return <p>{shown}</p>
  }
  const { rerender } = render(<Page shown="old" />)
  rerender(<Page shown="new" />)
  expect(pressed.mock.calls).toEqual([['new']])
})
