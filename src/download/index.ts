/**
 * Downloading originals: the one place that decides which files a photo, a selection or an album downloads, and
 * how they reach the browser.
 *
 *  - `downloadsOf(media)` lists the originals of one photo. A RAW+JPEG pair is one item in the library but two
 *    files, so it lists both, each named by its type. The viewer's download buttons are made from it, and so are
 *    the files of a selection.
 *  - `downloadSelection(target, deps)` downloads the originals of a selection (`string[]` of photo ids) or of a
 *    whole album (`{ albumId }`). One file is fetched with its direct link (`/api/assets/{id}/original?download=1`,
 *    which the server sends as an attachment). More than one go through `MULTI_FILE`.
 *
 * ZIP downloads (SHR-5, server/README.md "Downloads"): `MULTI_FILE` is `archive`. It asks
 * `POST /api/downloads/links` for a five-minute link to a streamed ZIP (`{albumId}`, so the server lists the album
 * itself, or `{assetIds}`; RAW partners are added by the server) and clicks it, so the browser's own download
 * manager saves it: no file is held in memory, and the page stays put. The link works only with this user's session
 * cookie. Recipients of a shared album use it the same way.
 *
 * `oneAtATime` (each direct link in turn, half a second apart) stays only as the fallback for a server that has no
 * ZIP endpoint (the route answers a bare 404 or 405); any other failure is reported, not papered over.
 */
import { isApiError, postJson } from '../api/http'
import type { Photo, ServerMedia } from '../types'
import { checkFile } from './foreign'

export type DownloadKind = 'original' | 'jpeg' | 'raw' | 'heif'
export type Download = { url: string; kind: DownloadKind }

const kindOf = (file: { isRaw: boolean; mime: string }): DownloadKind =>
  file.isRaw ? 'raw' : file.mime === 'image/jpeg' ? 'jpeg' : file.mime === 'image/heic' || file.mime === 'image/heif' ? 'heif' : 'original'

/** The originals of one photo: the file itself, and for a RAW+JPEG pair both files, each named by type. */
export function downloadsOf(media: ServerMedia): Download[] {
  if (!media.pair) return [{ url: media.downloadUrl, kind: 'original' }]
  return [
    { url: media.downloadUrl, kind: kindOf(media) },
    { url: media.pair.downloadUrl, kind: kindOf(media.pair) },
  ]
}

/** What to download: some photos of the library, by id, or every photo of an album. */
export type DownloadTarget = readonly string[] | { albumId: string }

export type DownloadDeps = {
  /** A loaded photo by id. */
  photo: (id: string) => Photo | undefined
  /** Every photo of an album (the store pages through it when it is not all loaded). */
  albumPhotos: (albumId: string) => Promise<Photo[]>
  /**
   * How many photos an album holds, when known. With it, an album bigger than one photo goes straight to the
   * archive without listing every photo first.
   */
  albumCount?: (albumId: string) => number | undefined
  /** Asks the server for a download link. Default: `POST /api/downloads/links`. */
  link?: (target: DownloadTarget) => Promise<DownloadLink>
  /** Starts the browser download of one URL. Default: a temporary `<a download>`. */
  trigger?: (url: string) => void
  /** Waits between files. Default: a timer. */
  sleep?: (ms: number) => Promise<void>
  /** Called once the files are known and the download is about to start. */
  onStart?: (plan: DownloadPlan) => void
  /** The ZIP is on its way, but without this many files (see `DownloadLink.leftOut`). */
  onLeftOut?: (files: number) => void
  /** Asks whether another person's file may be downloaded; throws the server's reason if not. Default: `checkFile`. */
  check?: (url: string) => Promise<void>
}

/** `archive`: one ZIP from the server. `one-at-a-time`: the fallback for a server without it. */
export type DownloadMethod = 'direct' | 'one-at-a-time' | 'archive'
/**
 * `files` is how many files the browser will save (a RAW+JPEG pair is two); `photos` how many library items that is
 * (a pair is one). For an album sent to the archive unlisted, both are the album's photo count.
 */
export type DownloadPlan = { files: number; photos: number; method: DownloadMethod }

/** A link for a native browser download (`GET`), valid for a few minutes and only with this user's session. */
/** `leftOut`: files that are not in the ZIP because their location cannot be removed (OP-063). */
export type DownloadLink = { url: string; expiresAt: string; leftOut?: number }

/** A way to download several files. `run` gets the target too, so a server archive can be asked for by album. */
export type MultiFileDownload = {
  method: DownloadMethod
  /** Refuse more files than this (`TooManyFiles`). */
  limit?: number
  run: (files: readonly Download[], target: DownloadTarget, deps: DownloadDeps) => Promise<void>
}

/** Pause between files when downloading one at a time; Chromium drops downloads started closer together. */
export const ONE_AT_A_TIME_GAP_MS = 500
/** More files than this are refused one at a time (hundreds of downloads would bury the browser). */
export const ONE_AT_A_TIME_LIMIT = 100

export class TooManyFiles extends Error {
  readonly files: number
  readonly limit: number
  constructor(files: number, limit: number) {
    super(`${files} files is more than ${limit} to download at once`)
    this.name = 'TooManyFiles'
    this.files = files
    this.limit = limit
  }
}

/** Clicks a temporary link: the server answers with `Content-Disposition: attachment`, so the page stays put. */
export function clickDownload(url: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = ''
  a.rel = 'noopener'
  a.hidden = true
  document.body.appendChild(a)
  a.click()
  a.remove()
}

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

/** The fallback for several files: each original's direct link in turn, `ONE_AT_A_TIME_GAP_MS` apart. */
export const oneAtATime: MultiFileDownload = {
  method: 'one-at-a-time',
  limit: ONE_AT_A_TIME_LIMIT,
  async run(files, _target, deps) {
    const trigger = deps.trigger ?? clickDownload
    const sleep = deps.sleep ?? wait
    for (let i = 0; i < files.length; i++) {
      if (i > 0) await sleep(ONE_AT_A_TIME_GAP_MS)
      trigger(files[i]!.url)
    }
  },
}

/** The server's limit on files in one archive (`OPENPHOTOS_DOWNLOAD_MAX_FILES`, default 10 000). */
export const ARCHIVE_LIMIT = 10_000

export const requestDownloadLink = (target: DownloadTarget): Promise<DownloadLink> =>
  postJson<DownloadLink>('/api/downloads/links', 'albumId' in target ? { albumId: target.albumId } : { assetIds: [...target] })

/** A server without the ZIP endpoint answers the route with a bare 404 (no error code) or 405. */
const noArchiveEndpoint = (error: unknown) => isApiError(error) && ((error.status === 404 && !error.code) || error.status === 405)

/** One ZIP from the server, saved by the browser's download manager (see the top). */
export const archive: MultiFileDownload = {
  method: 'archive',
  limit: ARCHIVE_LIMIT,
  async run(files, target, deps) {
    let link: DownloadLink
    try {
      link = await (deps.link ?? requestDownloadLink)(target)
    } catch (error) {
      if (!noArchiveEndpoint(error)) throw error
      const all = files.length > 0 || !('albumId' in target) ? files : await filesOf(target, deps)
      if (all.length > ONE_AT_A_TIME_LIMIT) throw new TooManyFiles(all.length, ONE_AT_A_TIME_LIMIT)
      // Tell the caller again, so it warns about the browser's prompt instead of promising a ZIP.
      deps.onStart?.({ files: all.length, photos: all.length, method: 'one-at-a-time' })
      return oneAtATime.run(all, target, deps)
    }
    ;(deps.trigger ?? clickDownload)(link.url)
    if (link.leftOut) deps.onLeftOut?.(link.leftOut)
  },
}

/** How more than one file is downloaded. */
const MULTI_FILE: MultiFileDownload = archive

async function photosOf(target: DownloadTarget, deps: DownloadDeps): Promise<Photo[]> {
  if ('albumId' in target) return deps.albumPhotos(target.albumId)
  return target.map((id) => deps.photo(id)).filter((p): p is Photo => p !== undefined)
}

const filesOf = async (target: DownloadTarget, deps: DownloadDeps) =>
  (await photosOf(target, deps)).flatMap((p) => (p.server ? downloadsOf(p.server) : []))

/**
 * Downloads the originals of a selection or an album. Resolves with what was done once the download has been
 * started (or every download, one at a time); rejects with `TooManyFiles` above the method's limit, and with the
 * server's `ApiError` when the archive link cannot be made (413 `too_many_files`, 404, offline).
 * `multi` replaces how several files are downloaded (tests).
 * Photos without a server original (the browser-only library) are skipped.
 */
export async function downloadSelection(
  target: DownloadTarget,
  deps: DownloadDeps,
  multi: MultiFileDownload = MULTI_FILE,
): Promise<DownloadPlan> {
  // A known album of several photos goes to the archive as it is: the server lists it, so nothing is paged here.
  const known = 'albumId' in target && multi.method === 'archive' ? deps.albumCount?.(target.albumId) : undefined
  if (known !== undefined && known > 1) {
    if (multi.limit !== undefined && known > multi.limit) throw new TooManyFiles(known, multi.limit)
    const plan: DownloadPlan = { files: known, photos: known, method: multi.method }
    deps.onStart?.(plan)
    await multi.run([], target, deps)
    return plan
  }
  const photos = (await photosOf(target, deps)).filter((p) => p.server)
  const files = photos.flatMap((p) => downloadsOf(p.server!))
  // A big timeline selection holds ids whose rows were never fetched: each counts as one file and goes into the
  // archive by id (the server adds the RAW of a pair).
  const unknown = 'albumId' in target ? [] : target.filter((id) => !deps.photo(id))
  if (unknown.length > 0 && files.length + unknown.length > 1) {
    const count = files.length + unknown.length
    if (multi.limit !== undefined && count > multi.limit) throw new TooManyFiles(count, multi.limit)
    const plan: DownloadPlan = { files: count, photos: photos.length + unknown.length, method: multi.method }
    deps.onStart?.(plan)
    await multi.run(files, [...photos.map((p) => p.id), ...unknown], deps)
    return plan
  }
  if (files.length === 0) return { files: 0, photos: 0, method: 'direct' }
  if (files.length === 1) {
    const plan: DownloadPlan = { files: 1, photos: 1, method: 'direct' }
    deps.onStart?.(plan)
    if (typeof photos[0]?.server?.ownerName === 'string') await (deps.check ?? checkFile)(files[0]!.url)
    ;(deps.trigger ?? clickDownload)(files[0]!.url)
    return plan
  }
  if (multi.limit !== undefined && files.length > multi.limit) throw new TooManyFiles(files.length, multi.limit)
  const plan: DownloadPlan = { files: files.length, photos: photos.length, method: multi.method }
  deps.onStart?.(plan)
  // A selection is sent as the photos' ids; the server adds the RAW of each pair.
  await multi.run(files, 'albumId' in target ? target : photos.map((p) => p.id), deps)
  return plan
}
