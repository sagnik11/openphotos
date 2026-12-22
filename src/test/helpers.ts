import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, vi } from 'vitest'

export const KEY = 'openphotos.library'
export type Seed = { id: string; name: string; url: string; createdAt: number; favorite: boolean; album: string }

export const photo = (over: Partial<Seed> & { id: string; name: string }): Seed => ({
  url: `data:image/png;base64,${over.id}`,
  createdAt: Date.UTC(2024, 0, 15, 12),
  favorite: false,
  album: 'Imports',
  ...over,
})
export const seedLibrary = (items: Seed[]) => localStorage.setItem(KEY, JSON.stringify(items))
export const stored = (): Seed[] => JSON.parse(localStorage.getItem(KEY) ?? '[]')
export const file = (name: string, type: string) => new File(['x'], name, { type, lastModified: 1_700_000_000_000 })
export const cards = () => screen.queryAllByRole('button', { name: /^Open / })
/** The tiles' photo names, without the words on them ("Open DSC_1, RAW"). */
export const names = () => cards().map((b) => b.getAttribute('aria-label')?.replace('Open ', '').replace(/, .*$/, ''))

class FakeFileReader {
  result: string | null = null
  onload: (() => void) | null = null
  readAsDataURL(f: File) {
    this.result = `data:${f.type};base64,${f.name}`
    queueMicrotask(() => this.onload?.())
  }
}

/** Deterministic ids and an instant FileReader for every test in the calling file. */
export function installFakeIdsAndReader() {
  let uuid = 0
  beforeEach(() => {
    uuid = 0
    vi.stubGlobal('FileReader', FakeFileReader)
    vi.spyOn(crypto, 'randomUUID').mockImplementation(() => `id-${++uuid}` as `${string}-${string}-${string}-${string}-${string}`)
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })
}

// applyAccept is off so that the non-image filter inside App is what gets exercised.
export const setup = () => userEvent.setup({ applyAccept: false })
export const fileInput = () => document.querySelector<HTMLInputElement>('input[type=file]')!
