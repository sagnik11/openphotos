import { act, fireEvent, render, screen } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { THUMB_RETRY_MS, ThumbLoaderProvider, useThumb, useThumbLoader } from './thumbLoader'

function Tile() {
  const ref = useRef<HTMLDivElement>(null)
  const thumb = useThumb('a', '/thumb', ref)
  return (
    <div ref={ref}>
      {thumb.src && <img alt="photo" src={thumb.src} onLoad={thumb.onLoad} onError={thumb.onError} />}
      {thumb.failed && <button onClick={thumb.retry}>again</button>}
      {thumb.loaded && 'loaded'}
    </div>
  )
}

function Grid() {
  return (
    <ThumbLoaderProvider value={useThumbLoader()}>
      <Tile />
    </ThumbLoaderProvider>
  )
}

beforeEach(() => void vi.useFakeTimers())
afterEach(() => void vi.useRealTimers())
const pass = (ms: number) => act(() => void vi.advanceTimersByTime(ms))

it('asks again by itself, then says it failed; a retry starts over', () => {
  render(<Grid />)
  pass(200)
  for (const pause of THUMB_RETRY_MS) {
    fireEvent.error(screen.getByAltText('photo'))
    expect(screen.queryByAltText('photo')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
    pass(pause + 200)
  }
  fireEvent.error(screen.getByAltText('photo'))
  fireEvent.click(screen.getByRole('button', { name: 'again' }))
  pass(200)
  expect(screen.queryByRole('button')).toBeNull()
  fireEvent.load(screen.getByAltText('photo'))
  expect(screen.getByText('loaded')).toBeInTheDocument()
})
