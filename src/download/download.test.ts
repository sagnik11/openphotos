import { describe, expect, it, vi } from 'vitest'
import { rowToPhoto } from '../store/rows'
import { row } from '../test/library'
import type { Photo } from '../types'
import { ApiError } from '../api/http'
import { ARCHIVE_LIMIT, downloadsOf, downloadSelection, ONE_AT_A_TIME_GAP_MS, ONE_AT_A_TIME_LIMIT, oneAtATime, TooManyFiles, type MultiFileDownload } from '.'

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
    await expect(downloadSelection(['a'], d)).resolves.toEqual({ files: 1, photos: 1, method: 'direct' })
    expect(trigger.mock.calls).toEqual([['/api/assets/a/original?download=1']])
    expect(sleeps).toEqual([])
    expect(d.onStart).toHaveBeenCalledWith({ files: 1, photos: 1, method: 'direct' })
  })

  it('downloads several as one ZIP: asks for a link with the photo ids and clicks it', async () => {
    const { deps: d, trigger } = deps([photoOf('a'), photoOf('b'), photoOf('c')])
    const link = vi.fn(async () => ({ url: '/api/downloads/tok', expiresAt: '2026-12-21T12:05:00Z' }))
    await expect(downloadSelection(['c', 'a', 'b'], { ...d, link })).resolves.toEqual({ files: 3, photos: 3, method: 'archive' })
    expect(link).toHaveBeenCalledWith(['c', 'a', 'b'])
    expect(trigger.mock.calls).toEqual([['/api/downloads/tok']])
    expect(d.onStart).toHaveBeenCalledWith({ files: 3, photos: 3, method: 'archive' })
  })

  it('sends a RAW+JPEG pair as one photo; the server adds the RAW', async () => {
    const { deps: d, trigger } = deps([pair()])
    const link = vi.fn(async () => ({ url: '/api/downloads/tok', expiresAt: '' }))
    await expect(downloadSelection(['jpg1'], { ...d, link })).resolves.toEqual({ files: 2, photos: 1, method: 'archive' })
    expect(link).toHaveBeenCalledWith(['jpg1'])
    expect(trigger).toHaveBeenCalledTimes(1)
  })

  it('sends a known album straight to the archive by id, without listing it', async () => {
    const { deps: d, trigger } = deps([])
    const link = vi.fn(async () => ({ url: '/api/downloads/al', expiresAt: '' }))
    await expect(downloadSelection({ albumId: 'al1' }, { ...d, link, albumCount: () => 250 })).resolves.toEqual({
      files: 250,
      photos: 250,
      method: 'archive',
    })
    expect(d.albumPhotos).not.toHaveBeenCalled()
    expect(link).toHaveBeenCalledWith({ albumId: 'al1' })
    expect(trigger.mock.calls).toEqual([['/api/downloads/al']])
  })

  it('lists an album of unknown size first; one photo downloads directly', async () => {
    const { deps: d, trigger } = deps([], [photoOf('x')])
    await downloadSelection({ albumId: 'al1' }, d)
    expect(d.albumPhotos).toHaveBeenCalledWith('al1')
    expect(trigger.mock.calls).toEqual([['/api/assets/x/original?download=1']])
  })

  it('says how many files the ZIP leaves out (their location cannot be removed)', async () => {
    const { deps: d, trigger } = deps([photoOf('a'), photoOf('b')])
    const onLeftOut = vi.fn()
    const link = vi.fn(async () => ({ url: '/api/downloads/tok', expiresAt: 'x', leftOut: 2 }))
    await downloadSelection(['a', 'b'], { ...d, link, onLeftOut })
    expect(trigger).toHaveBeenCalledWith('/api/downloads/tok')
    expect(onLeftOut).toHaveBeenCalledWith(2)
  })

  it('reports a refused archive (413 too_many_files) and starts nothing', async () => {
    const { deps: d, trigger } = deps([photoOf('a'), photoOf('b')])
    const link = vi.fn(async () => Promise.reject(new ApiError({ status: 413, code: 'too_many_files' })))
    await expect(downloadSelection(['a', 'b'], { ...d, link })).rejects.toMatchObject({ code: 'too_many_files' })
    expect(trigger).not.toHaveBeenCalled()
  })

  it('falls back to one file at a time, a short gap apart, when the server has no ZIP endpoint', async () => {
    const { deps: d, trigger, sleeps } = deps([photoOf('a'), photoOf('b'), photoOf('c')])
    const link = vi.fn(async () => Promise.reject(new ApiError({ status: 404, message: 'Not Found' })))
    await downloadSelection(['c', 'a', 'b'], { ...d, link })
    expect(trigger.mock.calls.map(([url]) => url)).toEqual([
      '/api/assets/c/original?download=1',
      '/api/assets/a/original?download=1',
      '/api/assets/b/original?download=1',
    ])
    expect(sleeps).toEqual([ONE_AT_A_TIME_GAP_MS, ONE_AT_A_TIME_GAP_MS])
  })

  it('does not fall back for an album that is gone (404 not_found)', async () => {
    const { deps: d, trigger } = deps([])
    const link = vi.fn(async () => Promise.reject(new ApiError({ status: 404, code: 'not_found' })))
    await expect(downloadSelection({ albumId: 'al1' }, { ...d, link, albumCount: () => 3 })).rejects.toBeInstanceOf(ApiError)
    expect(trigger).not.toHaveBeenCalled()
  })

  it('downloads one at a time with the fallback method, and refuses more than its limit before starting any', async () => {
    const { deps: d, trigger } = deps([photoOf('a'), photoOf('b')])
    await expect(downloadSelection(['a', 'b'], d, oneAtATime)).resolves.toEqual({ files: 2, photos: 2, method: 'one-at-a-time' })
    expect(trigger).toHaveBeenCalledTimes(2)
    const photos = Array.from({ length: ONE_AT_A_TIME_LIMIT + 1 }, (_, i) => photoOf(`p${i}`))
    const many = deps(photos)
    await expect(downloadSelection(photos.map((p) => p.id), many.deps, oneAtATime)).rejects.toBeInstanceOf(TooManyFiles)
    expect(many.trigger).not.toHaveBeenCalled()
  })

  it('refuses an album bigger than the archive limit before asking the server', async () => {
    const { deps: d } = deps([])
    const link = vi.fn()
    await expect(downloadSelection({ albumId: 'al1' }, { ...d, link, albumCount: () => ARCHIVE_LIMIT + 1 })).rejects.toBeInstanceOf(TooManyFiles)
    expect(link).not.toHaveBeenCalled()
  })

  it('skips photos it does not know and does nothing for none', async () => {
    const { deps: d, trigger } = deps([])
    await expect(downloadSelection(['gone'], d)).resolves.toEqual({ files: 0, photos: 0, method: 'direct' })
    expect(trigger).not.toHaveBeenCalled()
  })

  it('hands the files and the target to another multi-file method', async () => {
    const run = vi.fn(async () => {})
    const custom: MultiFileDownload = { method: 'archive', run }
    const { deps: d } = deps([photoOf('a'), photoOf('b')])
    await downloadSelection({ albumId: 'al1' }, { ...d, albumPhotos: async () => [photoOf('a'), photoOf('b')] }, custom)
    expect(run).toHaveBeenCalledWith(expect.any(Array), { albumId: 'al1' }, expect.any(Object))
  })
})
