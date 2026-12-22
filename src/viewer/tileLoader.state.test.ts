import { expect, it } from 'vitest'
import { TileLoader, type TilesState } from './tileLoader'

const settle = () => new Promise((resolve) => setTimeout(resolve))

it('says when the wanted tiles are loading, here, or did not load, and asks again', async () => {
  let down = true
  const states: TilesState[] = []
  const loader = new TileLoader<string>({
    load: async (url) => {
      if (down && url === '/b') throw new Error('offline')
      return url
    },
    onState: (state) => states.push(state),
  })
  loader.want([{ key: 'a', url: '/a' }, { key: 'b', url: '/b' }])
  expect(loader.state).toBe('loading')
  await settle()
  expect(loader.state).toBe('failed')
  down = false
  loader.retry()
  expect(loader.state).toBe('loading')
  await settle()
  expect(loader.state).toBe('ready')
  expect(states.at(-1)).toBe('ready')
})
