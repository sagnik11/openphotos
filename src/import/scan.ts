import { SUPPORTED_EXTENSIONS } from '../upload/files'
import { NO_FACTS, parseJson, parseXmp, type AlbumSidecar, type Facts, type PhotoSidecar } from './sidecars'
import { readZip, ZipError, type ZipFailure } from './zip'

/** One file of what the user chose: on disk, or inside an archive. */
type SourceFile = {
  path: string
  /** Its path in lower case (`IMG_1.JPG` with `IMG_1.jpg.xmp` is common), unique over all archives. */
  key: string
  size: number
  modified: number
  type: string
  stored: boolean
  open: () => Promise<Blob>
}

export type ImportPhoto = {
  path: string
  /** The name it had when it was first uploaded, where a sidecar says so. */
  name: string
  mime: string
  size: number
  modified: number
  /** From the sidecar; null when only the file itself can tell. */
  sha256: string | null
  facts: Facts
  open: () => Promise<Blob>
}

export type ArchiveProblem = { name: string; reason: ZipFailure }
export type FileProblem = {
  path: string
  /**
   * `compressed`: in an archive that was packed again, and too big to unpack here. `sidecar`: it cannot be read, so the
   * photo comes without it. `newer`: written by a newer OpenPhotos.
   */
  reason: 'compressed' | 'empty' | 'sidecar' | 'newer'
}

export type Scan = {
  photos: ImportPhoto[]
  bytes: number
  albums: AlbumSidecar[]
  /** Exports of which not every part was chosen. */
  missingParts: { parts: number; missing: number[] }[]
  archives: ArchiveProblem[]
  problems: FileProblem[]
  /** Files that are neither photos nor sidecars. */
  ignored: number
}

const MAX_SIDECAR = 100 * 1024 * 1024
/** Files read at the same time. */
const READERS = 8

const baseName = (path: string) => path.slice(path.lastIndexOf('/') + 1)
const extension = (path: string) => {
  const name = baseName(path)
  const dot = name.lastIndexOf('.')
  return dot < 0 ? '' : name.slice(dot + 1).toLowerCase()
}
const withoutExtension = (path: string) => path.slice(0, path.length - extension(path).length - 1)
/** What systems leave in folders and archives, `._IMG_1.jpg` included, which only looks like a photo. */
const isLitter = (path: string) =>
  path.split('/').some((part) => part.startsWith('.') || part === '__MACOSX') || /^(thumbs\.db|desktop\.ini)$/i.test(baseName(path))

const pathOf = (file: File) => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name

async function eachOf<T>(items: T[], signal: AbortSignal, work: (item: T) => Promise<void>) {
  let next = 0
  const reader = async () => {
    while (next < items.length) {
      signal.throwIfAborted()
      await work(items[next++]!)
    }
  }
  await Promise.all(Array.from({ length: READERS }, reader))
}

/** The files the user chose, with those in ZIP files in their place. */
async function openArchives(files: File[], signal: AbortSignal, broken: ArchiveProblem[]): Promise<SourceFile[]> {
  const sources: SourceFile[] = []
  for (const [index, file] of files.entries()) {
    signal.throwIfAborted()
    const path = pathOf(file)
    if (isLitter(path)) continue
    if (extension(path) !== 'zip') {
      const { size, type, lastModified: modified } = file
      sources.push({ path, key: path.toLowerCase(), size, modified, type, stored: true, open: async () => file })
      continue
    }
    try {
      for (const entry of await readZip(file)) {
        if (!isLitter(entry.path)) sources.push({ ...entry, key: `${index}:${entry.path.toLowerCase()}`, type: '' })
      }
    } catch (error) {
      // A file that cannot be read at all is told like one that breaks off.
      broken.push({ name: file.name, reason: error instanceof ZipError ? error.reason : 'incomplete' })
    }
  }
  return sources
}

/**
 * Looks through what the user chose, ZIP files opened, and reads every sidecar. No photo is read here.
 * `onProgress` counts sidecars.
 */
export async function scan(files: File[], signal: AbortSignal, onProgress: (done: number, total: number) => void = () => {}): Promise<Scan> {
  const archives: ArchiveProblem[] = []
  const problems: FileProblem[] = []
  const pictures: SourceFile[] = []
  const sidecars: SourceFile[] = []
  let ignored = 0
  for (const source of await openArchives(files, signal, archives)) {
    const kind = extension(source.path)
    if (SUPPORTED_EXTENSIONS.has(kind)) pictures.push(source)
    else if ((kind === 'json' || kind === 'xmp') && source.size <= MAX_SIDECAR) sidecars.push(source)
    else if (baseName(source.path) !== 'README.txt') ignored++
  }

  const owners = new Set(pictures.flatMap(({ key }) => [key, withoutExtension(key)]))
  const json = new Map<string, PhotoSidecar>()
  const xmp = new Map<string, Facts>()
  const albums = new Map<string, AlbumSidecar>()
  const exports = new Map<string, { parts: number; have: Set<number> }>()
  // XMP is only for photos that have no JSON of ours, which says more.
  const isJson = (source: SourceFile) => extension(source.path) === 'json'
  const told = new Set<string>()
  let read = 0
  onProgress(0, sidecars.length)
  const readOne = async (source: SourceFile) => {
    const key = withoutExtension(source.key)
    const beside = owners.has(key)
    try {
      if (!isJson(source)) {
        if (beside && !told.has(key)) xmp.set(key, parseXmp(await (await source.open()).text()))
        return
      }
      const found = parseJson(await (await source.open()).text())
      if (found?.kind === 'photo') {
        json.set(key, found.photo)
        told.add(key).add(withoutExtension(key))
      } else if (found?.kind === 'album') addAlbum(albums, found.album)
      else if (found?.kind === 'newer') problems.push({ path: source.path, reason: 'newer' })
      else if (found?.kind === 'manifest') {
        const { exportId, part, parts } = found.manifest
        const known = exports.get(exportId) ?? { parts, have: new Set() }
        exports.set(exportId, { parts, have: known.have.add(part) })
      }
    } catch {
      // Someone else's file in the folder is no problem; a photo's sidecar or an album is.
      if (beside || /(^|\/)albums\/[^/]+$/.test(source.path)) problems.push({ path: source.path, reason: 'sidecar' })
    } finally {
      onProgress(++read, sidecars.length)
    }
  }
  await eachOf(sidecars.filter(isJson), signal, readOne)
  await eachOf(sidecars.filter((s) => !isJson(s)), signal, readOne)
  signal.throwIfAborted()

  const photos: ImportPhoto[] = []
  const seen = new Set<string>()
  for (const { path, key, size, modified, type, stored, open } of pictures) {
    const about = json.get(key)
    // The same photo twice, as when a part was chosen twice.
    if (about?.sha256 && seen.has(about.sha256)) continue
    if (size === 0 || !stored) {
      problems.push({ path, reason: size === 0 ? 'empty' : 'compressed' })
      continue
    }
    if (about?.sha256) seen.add(about.sha256)
    photos.push({
      path,
      name: about?.fileName && SUPPORTED_EXTENSIONS.has(extension(about.fileName)) ? about.fileName : baseName(path),
      mime: about?.mime || type,
      size,
      modified: about?.modified ?? modified,
      sha256: about?.sha256 ?? null,
      facts: about?.facts ?? xmp.get(key) ?? xmp.get(withoutExtension(key)) ?? NO_FACTS,
      open,
    })
  }
  const missingParts = [...exports.values()].flatMap(({ parts, have }) => {
    const missing = Array.from({ length: Math.min(parts, 10_000) }, (_, i) => i + 1).filter((n) => !have.has(n))
    return missing.length ? [{ parts, missing }] : []
  })
  const bytes = photos.reduce((sum, p) => sum + p.size, 0)
  return { photos, bytes, albums: [...albums.values()], missingParts, archives, problems, ignored }
}

/** Each part of an export lists its own photos of an album: together they are the album. */
function addAlbum(albums: Map<string, AlbumSidecar>, album: AlbumSidecar) {
  const known = albums.get(album.id)
  if (!known) {
    albums.set(album.id, album)
    return
  }
  const have = new Set(known.photos.map((p) => p.sha256))
  const cover = known.cover ?? album.cover
  albums.set(album.id, { ...known, cover, photos: [...known.photos, ...album.photos.filter((p) => !have.has(p.sha256))] })
}
