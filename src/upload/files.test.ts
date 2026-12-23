import { describe, expect, it } from 'vitest'
import { createAnnouncer } from './announce'
import type { UploadSummary } from './engine'
import { ACCEPT, collectDropped, filterUploadable, recheckEmpty } from './files'

const f = (name: string, size = 5) => new File([new Uint8Array(size)], name)

describe('filterUploadable', () => {
  it('keeps photos, HEIC/AVIF/RAW and videos, and reports the rest with a reason', () => {
    const { accepted, skipped } = filterUploadable([
      f('a.JPG'),
      f('b.heic'),
      f('c.avif'),
      f('d.CR3'),
      f('e.mov'),
      f('notes.txt'),
      f('empty.jpg', 0),
      f('.DS_Store'),
      f('noext'),
    ])
    expect(accepted).toHaveLength(5)
    expect(skipped).toEqual([
      { name: 'notes.txt', reason: 'unsupported', type: 'TXT' },
      { name: 'empty.jpg', reason: 'empty', type: 'JPG' },
      { name: '.DS_Store', reason: 'side-file', type: 'DS_STORE' },
      { name: 'noext', reason: 'unsupported', type: '' },
    ])
  })

  it('tells the files a camera writes next to a video from a file that is missing', () => {
    const { accepted, skipped } = filterUploadable([
      f('C0001.MOV'),
      f('C0001M01.XML'),
      f('C0001.THM', 0),
      f('DJI_0001.LRF'),
      f('DJI_0001.SRT'),
      f('IMG_1.AAE'),
      f('A001_C001.RMD'),
      f('clip.xyz'),
    ])
    expect(accepted).toHaveLength(1)
    expect(skipped.filter((s) => s.reason === 'side-file')).toHaveLength(6)
    expect(skipped.filter((s) => s.reason !== 'side-file')).toEqual([{ name: 'clip.xyz', reason: 'unsupported', type: 'XYZ' }])
  })

  it('accepts the same extensions in the picker', () => {
    expect(ACCEPT).toContain('.heic')
    expect(ACCEPT).toContain('.dng')
    expect(ACCEPT).toContain('video/*')
  })
})

describe('a video the browser reports with 0 bytes', () => {
  const quick = { tries: 3, delayMs: 1 }

  it('is taken when the browser finds its bytes a moment later', async () => {
    let asked = 0
    const input = { file: f('C0001.MOV', 0), relativePath: 'DCIM/C0001.MOV', reread: async () => f('C0001.MOV', ++asked < 2 ? 0 : 9) }
    const { accepted, skipped } = await recheckEmpty([input], quick)
    expect(accepted).toMatchObject([{ relativePath: 'DCIM/C0001.MOV', file: { size: 9 } }])
    expect(skipped).toEqual([])
  })

  it('is reported by name when it stays empty', async () => {
    const { accepted, skipped } = await recheckEmpty([f('C0001.MOV', 0), { file: f('b.mov', 0), reread: async () => null }], quick)
    expect(accepted).toEqual([])
    expect(skipped).toEqual([
      { name: 'C0001.MOV', reason: 'empty', type: 'MOV' },
      { name: 'b.mov', reason: 'empty', type: 'MOV' },
    ])
  })
})

describe('collectDropped', () => {
  const unreadable = (name: string) => ({
    isFile: true,
    isDirectory: false,
    name,
    fullPath: `/${name}`,
    file: (_ok: unknown, fail: (e: unknown) => void) => fail(new DOMException('no', 'NotFoundError')),
  })
  const dropOf = (entry: unknown, file: File | null) =>
    ({ items: [{ kind: 'file', webkitGetAsEntry: () => entry, getAsFile: () => file }], files: [] }) as unknown as DataTransfer

  it('reports a file the browser will not hand over instead of losing it', async () => {
    const inputs = await collectDropped(dropOf(unreadable('C0001.MOV'), null))
    expect(filterUploadable(inputs)).toEqual({ accepted: [], skipped: [{ name: 'C0001.MOV', reason: 'unreadable', type: 'MOV' }] })
  })

  it('takes the file from the plain list when its entry cannot be read', async () => {
    const inputs = await collectDropped(dropOf(unreadable('C0001.MOV'), f('C0001.MOV')))
    expect(filterUploadable(inputs).accepted).toHaveLength(1)
  })

  it('walks nested folders and keeps relative paths', async () => {
    const file = (name: string) => ({
      isFile: true,
      isDirectory: false,
      name,
      fullPath: `/Trip/day1/${name}`,
      file: (ok: (f: File) => void) => ok(f(name)),
    })
    const batches = [[file('a.jpg'), file('b.jpg')], [file('c.jpg')], []]
    const dir = {
      isFile: false,
      isDirectory: true,
      name: 'day1',
      fullPath: '/Trip/day1',
      createReader: () => ({ readEntries: (ok: (e: unknown[]) => void) => ok(batches.shift() ?? []) }),
    }
    const dt = { items: [{ kind: 'file', webkitGetAsEntry: () => dir, getAsFile: () => null }], files: [] } as unknown as DataTransfer
    const out = await collectDropped(dt)
    expect(out.map((i) => ('file' in i ? i.relativePath : null))).toEqual([
      'Trip/day1/a.jpg',
      'Trip/day1/b.jpg',
      'Trip/day1/c.jpg',
    ])
  })
})

describe('createAnnouncer', () => {
  const summary = (over: Partial<UploadSummary>): UploadSummary => ({
    total: 4,
    queued: 0,
    active: 1,
    paused: 0,
    done: 0,
    duplicate: 0,
    failed: 0,
    interrupted: 0,
    busy: true,
    bytesTotal: 100,
    bytesDone: 0,
    percent: 0,
    speed: 0,
    etaSeconds: null,
    offline: false,
    storage: null,
    ...over,
  })
  const t = (key: string, o?: Record<string, unknown>) => `${key}${o ? JSON.stringify(o) : ''}`

  it('speaks at milestones only, not for every percent', () => {
    const next = createAnnouncer(t)
    const said: string[] = []
    for (let p = 0; p <= 100; p++) {
      const m = next(summary({ percent: p, busy: p < 100, done: p === 100 ? 4 : 0 }), null)
      if (m) said.push(m)
    }
    expect(said).toHaveLength(4)
    expect(said[0]).toContain('"percent":25')
    expect(said[2]).toContain('"percent":75')
    expect(said[3]).toContain('upload.announce.finished')
  })

  it('announces a new batch once, and offline then online', () => {
    const next = createAnnouncer(t)
    const notice = { id: 1, added: 3, resumed: 0, skipped: [
      { name: 'x.txt', reason: 'unsupported' as const, type: 'TXT' },
      { name: 'x.xml', reason: 'side-file' as const, type: 'XML' },
    ] }
    expect(next(summary({}), notice)).toContain('"skipped":1')
    expect(next(summary({}), notice)).toBeNull()
    expect(next(summary({ offline: true }), notice)).toBe('upload.announce.offline')
    expect(next(summary({ offline: false }), notice)).toBe('upload.announce.online')
  })
})
