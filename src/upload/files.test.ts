import { describe, expect, it } from 'vitest'
import { createAnnouncer } from './announce'
import type { UploadSummary } from './engine'
import { ACCEPT, collectDropped, filterUploadable } from './files'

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
      { name: 'notes.txt', reason: 'unsupported' },
      { name: 'empty.jpg', reason: 'empty' },
      { name: '.DS_Store', reason: 'unsupported' },
      { name: 'noext', reason: 'unsupported' },
    ])
  })

  it('accepts the same extensions in the picker', () => {
    expect(ACCEPT).toContain('.heic')
    expect(ACCEPT).toContain('.dng')
    expect(ACCEPT).toContain('video/*')
  })
})

describe('collectDropped', () => {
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
    const notice = { id: 1, added: 3, resumed: 0, skipped: [{ name: 'x.txt', reason: 'unsupported' as const }] }
    expect(next(summary({}), notice)).toContain('"skipped":1')
    expect(next(summary({}), notice)).toBeNull()
    expect(next(summary({ offline: true }), notice)).toBe('upload.announce.offline')
    expect(next(summary({ offline: false }), notice)).toBe('upload.announce.online')
  })
})
