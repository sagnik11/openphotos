import { describe, expect, it } from 'vitest'
import { dropAnchor, moveInOrder, stepAnchor, type MoveStep } from './reorder'

const order = ['a', 'b', 'c', 'd', 'e']
const after = (moved: string[], step: MoveStep) => {
  const before = stepAnchor(order, new Set(moved), step)
  return before === undefined ? null : moveInOrder(order, new Set(moved), before).join('')
}

describe('stepAnchor', () => {
  it('moves one photo a step, or to an end', () => {
    expect(after(['c'], 'earlier')).toBe('acbde')
    expect(after(['c'], 'later')).toBe('abdce')
    expect(after(['c'], 'start')).toBe('cabde')
    expect(after(['c'], 'end')).toBe('abdec')
  })

  it('moves several together, gathering those that are apart', () => {
    expect(after(['b', 'c'], 'later')).toBe('adbce')
    expect(after(['b', 'd'], 'earlier')).toBe('bdace')
    expect(after(['b', 'd'], 'later')).toBe('acebd')
    expect(after(['a', 'c'], 'earlier')).toBe('acbde')
    expect(after(['c', 'e'], 'later')).toBe('abdce')
  })

  it('does nothing at the ends', () => {
    expect(after(['a'], 'earlier')).toBeNull()
    expect(after(['a', 'b'], 'start')).toBeNull()
    expect(after(['e'], 'later')).toBeNull()
    expect(after(['d', 'e'], 'end')).toBeNull()
    expect(after(['x'], 'end')).toBeNull()
  })
})

describe('dropAnchor', () => {
  it('lands in front of or behind the photo under the pointer', () => {
    expect(dropAnchor(order, new Set(['d']), 1, false)).toBe('b')
    expect(dropAnchor(order, new Set(['d']), 1, true)).toBe('c')
    expect(dropAnchor(order, new Set(['a']), 4, true)).toBeNull()
  })

  it('skips the dragged photos and ignores a drop that changes nothing', () => {
    expect(dropAnchor(order, new Set(['b', 'c']), 0, true)).toBeUndefined()
    expect(dropAnchor(order, new Set(['b']), 1, false)).toBeUndefined()
    expect(dropAnchor(order, new Set(['b', 'd']), 1, false)).toBe('c')
  })
})
