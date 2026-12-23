import { afterEach, describe, expect, it } from 'vitest'
import { fakeLibrary, flush, row } from '../test/library'
import { photo, seedLibrary, stored } from '../test/helpers'
import type { UploadItemView, UploadState } from '../upload/engine'
import {
  clearLocalLibrary,
  localPhotos,
  migrationMark,
  reopenMigration,
  runMigration,
  setMigrationMark,
  type MigrationDeps,
} from './migration'

/** The upload queue, reduced to what the migration uses; `finish` plays the server's answers. */
function fakeEngine() {
  let items: UploadItemView[] = []
  const listeners = new Set<() => void>()
  const emit = () => {
    for (const l of [...listeners]) l()
  }
  let n = 0
  const engine: MigrationDeps['engine'] = {
    add(inputs) {
      const ids = inputs.map(() => `u${++n}`)
      for (const [i, input] of inputs.entries()) {
        const file = input instanceof File ? input : input.file
        items = [...items, { id: ids[i], name: file.name, file, state: 'queued', assetId: null } as UploadItemView]
      }
      emit()
      return { added: inputs.length, resumed: 0, ids }
    },
    subscribe(listener) {
      listeners.add(listener)
      return () => void listeners.delete(listener)
    },
    getSnapshot: () => ({ items, summary: {} as never }),
  }
  return {
    engine,
    items: () => items,
    finish(name: string, state: UploadState, assetId: string | null) {
      items = items.map((i) => (i.name === name ? { ...i, state, assetId } : i))
      emit()
    },
    drop(name: string) {
      items = items.filter((i) => i.name !== name)
      emit()
    },
  }
}

const jpeg = (id: string) => `data:image/jpeg;base64,${btoa(id)}`

afterEach(() => localStorage.clear())

describe('migrating a 0.1.0 library', () => {
  it('uploads every photo with its name and date, then sets favorites and albums', async () => {
    seedLibrary([
      photo({ id: '1', name: 'Harbor', url: jpeg('1'), favorite: true, album: 'Lisbon', createdAt: Date.UTC(2023, 4, 1) }),
      photo({ id: '2', name: 'Tram', url: jpeg('2'), album: 'Lisbon' }),
      photo({ id: '3', name: 'Cat', url: jpeg('3'), album: 'Home' }),
    ])
    const lib = fakeLibrary()
    for (const id of ['A1', 'A2', 'A3']) lib.upsert(row({ id })) // what the uploads create
    await lib.api.createAlbum('Home', []) // an album with that name already exists: it is reused
    const fake = fakeEngine()
    const progress: number[] = []
    const run = runMigration(localPhotos(), { engine: fake.engine, api: lib.api }, (p) => progress.push(p.finished))
    await flush()
    const files = fake.items().map((i) => i.file!)
    expect(files.map((f) => f.name)).toEqual(['Harbor.jpg', 'Tram.jpg', 'Cat.jpg'])
    expect(files[0]!.lastModified).toBe(Date.UTC(2023, 4, 1))
    fake.finish('Harbor.jpg', 'done', 'A1')
    fake.finish('Tram.jpg', 'duplicate', 'A2') // already on the server (SHA-256): still counts
    fake.finish('Cat.jpg', 'done', 'A3')
    const result = await run
    expect(result).toEqual({ total: 3, uploaded: 3, failed: 0, incomplete: false })
    expect(progress.at(-1)).toBe(3)
    expect(lib.api.setFavorite).toHaveBeenCalledTimes(1)
    expect(lib.api.setFavorite).toHaveBeenCalledWith('A1', true)
    expect(lib.api.createAlbum).toHaveBeenLastCalledWith('Lisbon', ['A1', 'A2'])
    expect(lib.api.addToAlbum).toHaveBeenCalledWith('al1', ['A3'])
    expect(migrationMark()).toBe('done')
  })

  it('reports what failed and keeps the local library (running again is safe)', async () => {
    seedLibrary([photo({ id: '1', name: 'A', url: jpeg('1') }), photo({ id: '2', name: 'B', url: jpeg('2') })])
    const lib = fakeLibrary()
    const fake = fakeEngine()
    const run = runMigration(localPhotos(), { engine: fake.engine, api: lib.api })
    await flush()
    fake.finish('A.jpg', 'done', 'A1')
    fake.drop('B.jpg') // cancelled and cleared from the queue
    expect(await run).toMatchObject({ uploaded: 1, failed: 1 })
    expect(migrationMark()).toBeNull()
    expect(stored()).toHaveLength(2)
  })

  it('counts files the server does not take as failed', async () => {
    seedLibrary([photo({ id: '1', name: 'Logo', url: 'data:image/svg+xml,%3Csvg%2F%3E' })])
    const fake = fakeEngine()
    const result = await runMigration(localPhotos(), { engine: fake.engine, api: fakeLibrary().api })
    expect(result).toMatchObject({ uploaded: 0, failed: 1 })
    expect(fake.items()).toEqual([])
  })

  it('remembers "not now", re-opens from Account, and clears the local copy on request', () => {
    seedLibrary([photo({ id: '1', name: 'A' })])
    setMigrationMark('dismissed')
    expect(migrationMark()).toBe('dismissed')
    reopenMigration()
    expect(migrationMark()).toBeNull()
    clearLocalLibrary()
    expect(localPhotos()).toEqual([])
    expect(migrationMark()).toBe('cleared')
  })
})
