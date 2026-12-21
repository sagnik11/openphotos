import { describe, expect, it, vi } from 'vitest'
import { rowToPhoto } from '../store/rows'
import { row } from '../test/library'
import type { Photo } from '../types'
import { downloadsOf, downloadSelection, ONE_AT_A_TIME_GAP_MS, ONE_AT_A_TIME_LIMIT, oneAtATime, TooManyFiles, type MultiFileDownload } from '.'

const photoOf = (id: string, over = {}) => rowToPhoto(row({ id, ...over }))
const pair = () =>
  photoOf('jpg1', {
    pair: { id: 'raw1', fileName: 'IMG_1.CR3', mime: 'image/x-canon-cr3', isRaw: true, original: 'o' },
  })

function deps(photos: Photo[], album: Photo[] = []) {
  const byId = new Map(photos.map((p) => [p.id, p]))
  const trigger = vi.fn()
  const sleeps: number[] = []
  return {
    trigger,
    sleeps,
    deps: {
      photo: (id: string) => byId.get(id),
      albumPhotos: vi.fn(async () => album),
      trigger,
      sleep: async (ms: number) => void sleeps.push(ms),
      onStart: vi.fn(),
    },
  }
}

describe('downloadsOf', () => {
  it('offers the original, or both files of a RAW+JPEG pair named by type', () => {
    expect(downloadsOf(photoOf('a').server!)).toEqual([{ url: '/api/assets/a/original?download=1', kind: 'original' }])
    expect(downloadsOf(pair().server!)).toEqual([
      { url: '/api/assets/jpg1/original?download=1', kind: 'jpeg' },
      { url: '/api/assets/raw1/original?download=1', kind: 'raw' },
    ])
  })
})

describe('downloadSelection', () => {
  it('downloads one photo with its direct link, with no gap and no notice', async () => {
    const { deps: d, trigger, sleeps } = deps([photoOf('a')])
    await expect(downloadSelection(['a'], d)).resolves.toEqual({ files: 1, method: 'direct' })
    expect(trigger.mock.calls).toEqual([['/api/assets/a/original?download=1']])
    expect(sleeps).toEqual([])
    expect(d.onStart).toHaveBeenCalledWith({ files: 1, method: 'direct' })
  })

  it('downloads several one at a time, a short gap apart, in selection order', async () => {
    const { deps: d, trigger, sleeps } = deps([photoOf('a'), photoOf('b'), photoOf('c')])
    await expect(downloadSelection(['c', 'a', 'b'], d)).resolves.toEqual({ files: 3, method: 'one-at-a-time' })
    expect(trigger.mock.calls.map(([url]) => url)).toEqual([
      '/api/assets/c/original?download=1',
      '/api/assets/a/original?download=1',
      '/api/assets/b/original?download=1',
    ])
    expect(sleeps).toEqual([ONE_AT_A_TIME_GAP_MS, ONE_AT_A_TIME_GAP_MS])
    // The caller hears of it before the first file, to warn about the browser's prompt.
    expect(d.onStart).toHaveBeenCalledWith({ files: 3, method: 'one-at-a-time' })
  })

  it('counts a RAW+JPEG pair as two files', async () => {
    const { deps: d, trigger } = deps([pair()])
    await expect(downloadSelection(['jpg1'], d)).resolves.toEqual({ files: 2, method: 'one-at-a-time' })
    expect(trigger).toHaveBeenCalledTimes(2)
  })

  it('downloads a whole album through the store, which pages through it', async () => {
    const { deps: d, trigger } = deps([], [photoOf('x'), photoOf('y')])
    await downloadSelection({ albumId: 'al1' }, d)
    expect(d.albumPhotos).toHaveBeenCalledWith('al1')
    expect(trigger).toHaveBeenCalledTimes(2)
  })

  it('skips photos it does not know and does nothing for none', async () => {
    const { deps: d, trigger } = deps([])
    await expect(downloadSelection(['gone'], d)).resolves.toEqual({ files: 0, method: 'direct' })
    expect(trigger).not.toHaveBeenCalled()
  })

  it('refuses more files than the one-at-a-time limit before starting any', async () => {
    const photos = Array.from({ length: ONE_AT_A_TIME_LIMIT + 1 }, (_, i) => photoOf(`p${i}`))
    const { deps: d, trigger } = deps(photos)
    await expect(downloadSelection(photos.map((p) => p.id), d)).rejects.toBeInstanceOf(TooManyFiles)
    expect(trigger).not.toHaveBeenCalled()
  })

  it('hands several files and the target to the multi-file method (the seam for the ZIP endpoint)', async () => {
    const run = vi.fn(async () => {})
    const archive: MultiFileDownload = { method: 'archive', run }
    const { deps: d, trigger } = deps([photoOf('a'), photoOf('b')])
    await expect(downloadSelection({ albumId: 'al1' }, { ...d, albumPhotos: async () => [photoOf('a'), photoOf('b')] }, archive)).resolves.toEqual({
      files: 2,
      method: 'archive',
    })
    expect(run).toHaveBeenCalledWith(expect.any(Array), { albumId: 'al1' }, expect.any(Object))
    expect(trigger).not.toHaveBeenCalled()
    expect(oneAtATime.method).toBe('one-at-a-time')
  })
})
