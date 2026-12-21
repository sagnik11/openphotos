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
 * ZIP downloads: the server's ZIP endpoint (`POST /api/downloads`) is not on main yet. Until it is, `MULTI_FILE`
 * is `oneAtATime`, which clicks each direct link in turn with a short gap (browsers may ask once to allow several
 * downloads; the caller says so). When the endpoint lands, write a `MultiFileDownload` with `method: 'archive'`
 * whose `run` asks it for the archive (`run` receives the target, so it can send `{assetIds}` or `{albumId}` and let
 * the server list the album) and point `MULTI_FILE` at it: that is the one line to change. The caller already has
 * the wording for an archive (`download.started.archive`).
 */
import type { Photo, ServerMedia } from '../types'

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
  /** Starts the browser download of one URL. Default: a temporary `<a download>`. */
  trigger?: (url: string) => void
  /** Waits between files. Default: a timer. */
  sleep?: (ms: number) => Promise<void>
  /** Called once the files are known and the download is about to start. */
  onStart?: (plan: DownloadPlan) => void
}

/** `archive` is for the server's ZIP endpoint, once it exists. */
export type DownloadMethod = 'direct' | 'one-at-a-time' | 'archive'
export type DownloadPlan = { files: number; method: DownloadMethod }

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

/** Today's fallback for several files: each original's direct link in turn, `ONE_AT_A_TIME_GAP_MS` apart. */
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

/** How more than one file is downloaded. The one line to change when the ZIP endpoint lands (see the top). */
const MULTI_FILE: MultiFileDownload = oneAtATime

async function photosOf(target: DownloadTarget, deps: DownloadDeps): Promise<Photo[]> {
  if ('albumId' in target) return deps.albumPhotos(target.albumId)
  return target.map((id) => deps.photo(id)).filter((p): p is Photo => p !== undefined)
}

/**
 * Downloads the originals of a selection or an album. Resolves with what was done once every download has been
 * started; rejects with `TooManyFiles` when the fallback would have to start more than `ONE_AT_A_TIME_LIMIT`.
 * `multi` replaces how several files are downloaded (tests).
 * Photos without a server original (the browser-only library) are skipped.
 */
export async function downloadSelection(
  target: DownloadTarget,
  deps: DownloadDeps,
  multi: MultiFileDownload = MULTI_FILE,
): Promise<DownloadPlan> {
  const photos = await photosOf(target, deps)
  const files = photos.flatMap((p) => (p.server ? downloadsOf(p.server) : []))
  if (files.length === 0) return { files: 0, method: 'direct' }
  if (files.length === 1) {
    const plan: DownloadPlan = { files: 1, method: 'direct' }
    deps.onStart?.(plan)
    ;(deps.trigger ?? clickDownload)(files[0]!.url)
    return plan
  }
  if (multi.limit !== undefined && files.length > multi.limit) throw new TooManyFiles(files.length, multi.limit)
  const plan: DownloadPlan = { files: files.length, method: multi.method }
  deps.onStart?.(plan)
  await multi.run(files, target, deps)
  return plan
}
