import { describe, expect, it } from 'vitest'
import { clickKind, isTextEntry, moveByBoxes, moveInRows, rangeIds, type Box } from './selection'

describe('rangeIds', () => {
  const order = ['a', 'b', 'c', 'd', 'e']
  it('takes both ends and everything between, in either direction', () => {
    expect(rangeIds(order, 'b', 'd')).toEqual(['b', 'c', 'd'])
    expect(rangeIds(order, 'd', 'b')).toEqual(['b', 'c', 'd'])
    expect(rangeIds(order, 'c', 'c')).toEqual(['c'])
  })
  it('is just the target without an anchor, or when the anchor left the list', () => {
    expect(rangeIds(order, null, 'c')).toEqual(['c'])
    expect(rangeIds(order, 'gone', 'c')).toEqual(['c'])
  })
  it('is empty for a target that is not in the list', () => {
    expect(rangeIds(order, 'a', 'zz')).toEqual([])
  })
})

describe('moveInRows', () => {
  // 10 tiles in rows of 4: 0-3, 4-7, 8-9.
  const shape = { count: 10, columns: 4, pageRows: 2 }
  it('moves left and right within a row, without wrapping', () => {
    expect(moveInRows('ArrowRight', 1, shape)).toBe(2)
    expect(moveInRows('ArrowRight', 3, shape)).toBe(3)
    expect(moveInRows('ArrowLeft', 4, shape)).toBe(4)
    expect(moveInRows('ArrowRight', 9, shape)).toBe(9)
  })
  it('moves up and down a column, landing on the last tile of a shorter last row', () => {
    expect(moveInRows('ArrowDown', 1, shape)).toBe(5)
    expect(moveInRows('ArrowDown', 7, shape)).toBe(9)
    expect(moveInRows('ArrowDown', 9, shape)).toBe(9)
    expect(moveInRows('ArrowUp', 9, shape)).toBe(5)
    expect(moveInRows('ArrowUp', 2, shape)).toBe(2)
  })
  it('Home and End go to the ends of the row, or of the list with Ctrl', () => {
    expect(moveInRows('Home', 6, shape)).toBe(4)
    expect(moveInRows('End', 5, shape)).toBe(7)
    expect(moveInRows('End', 8, shape)).toBe(9)
    expect(moveInRows('Home', 6, shape, true)).toBe(0)
    expect(moveInRows('End', 1, shape, true)).toBe(9)
  })
  it('PageUp and PageDown move by a screen of rows, stopping at the first and last rows', () => {
    expect(moveInRows('PageDown', 1, shape)).toBe(9)
    expect(moveInRows('PageDown', 0, { ...shape, pageRows: 1 })).toBe(4)
    expect(moveInRows('PageDown', 2, shape)).toBe(9)
    expect(moveInRows('PageUp', 9, shape)).toBe(1)
    expect(moveInRows('PageUp', 6, shape)).toBe(2)
  })
  it('copes with an empty list and a grid of one column', () => {
    expect(moveInRows('ArrowDown', 0, { count: 0, columns: 4, pageRows: 1 })).toBe(0)
    expect(moveInRows('ArrowDown', 0, { count: 3, columns: 1, pageRows: 1 })).toBe(1)
    expect(moveInRows('ArrowRight', 0, { count: 3, columns: 1, pageRows: 1 })).toBe(0)
  })
})

describe('moveByBoxes (masonry columns)', () => {
  // Two columns of different heights: 0 and 1 on the left, 2 and 3 on the right.
  const box = (left: number, top: number, height: number): Box => ({ left, top, right: left + 100, bottom: top + height })
  const boxes = [box(0, 0, 150), box(0, 160, 100), box(110, 0, 80), box(110, 90, 200)]
  it('follows the tiles on screen', () => {
    expect(moveByBoxes('ArrowDown', 0, boxes, 500)).toBe(1)
    expect(moveByBoxes('ArrowRight', 0, boxes, 500)).toBe(2)
    expect(moveByBoxes('ArrowRight', 1, boxes, 500)).toBe(3)
    expect(moveByBoxes('ArrowLeft', 3, boxes, 500)).toBe(1)
    expect(moveByBoxes('ArrowUp', 3, boxes, 500)).toBe(2)
  })
  it('stays put at an edge; Home and End go to the first and last tile', () => {
    expect(moveByBoxes('ArrowUp', 0, boxes, 500)).toBe(0)
    expect(moveByBoxes('ArrowLeft', 1, boxes, 500)).toBe(1)
    expect(moveByBoxes('Home', 3, boxes, 500)).toBe(0)
    expect(moveByBoxes('End', 0, boxes, 500)).toBe(3)
  })
  it('PageDown goes to the tile nearest a screen below', () => {
    expect(moveByBoxes('PageDown', 0, boxes, 150)).toBe(1)
    expect(moveByBoxes('PageUp', 1, boxes, 150)).toBe(0)
  })
})

describe('clickKind and isTextEntry', () => {
  it('reads the modifier keys of a click', () => {
    expect(clickKind({ shiftKey: true, ctrlKey: false, metaKey: false })).toBe('range')
    expect(clickKind({ shiftKey: false, ctrlKey: true, metaKey: false })).toBe('toggle')
    expect(clickKind({ shiftKey: false, ctrlKey: false, metaKey: true })).toBe('toggle')
    expect(clickKind({ shiftKey: false, ctrlKey: false, metaKey: false })).toBe('plain')
  })
  it('knows where text is typed', () => {
    const text = document.createElement('input')
    const box = document.createElement('input')
    box.type = 'checkbox'
    expect(isTextEntry(text)).toBe(true)
    expect(isTextEntry(document.createElement('textarea'))).toBe(true)
    expect(isTextEntry(box)).toBe(false)
    expect(isTextEntry(document.createElement('button'))).toBe(false)
    expect(isTextEntry(null)).toBe(false)
  })
})
