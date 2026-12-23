import type { UploadInput } from './engine'

// The server decides a file's type by its extension (server/src/openphotos/uploads/media.py), so the client filters the
// same way. formats.test.ts compares the two lists.
const PHOTO = ['jpg', 'jpeg', 'jpe', 'jfif', 'png', 'gif', 'webp', 'tif', 'tiff', 'heic', 'heif', 'hif', 'avif']
const RAW = [
  'dng', 'cr2', 'cr3', 'crw', 'nef', 'nrw', 'arw', 'srf', 'sr2', 'raf', 'orf', 'rw2', 'rwl', 'pef', 'srw', 'x3f',
  '3fr', 'iiq', 'erf', 'kdc', 'dcr', 'mrw', 'mos', 'fff', 'mef', 'gpr', 'ori', 'raw', 'ptx', 'k25',
]
const VIDEO = [
  'mp4', 'm4v', 'mov', 'qt', 'mkv', 'webm', 'avi', 'mts', 'm2ts', 'm2t', 'tod', 'mpg', 'mpeg', 'mxf', '3gp', '3g2',
  // Stored without a preview: the server has nothing that can open them.
  'braw', 'r3d', 'crm', 'nev',
]

export const SUPPORTED_EXTENSIONS: ReadonlySet<string> = new Set([...PHOTO, ...RAW, ...VIDEO])

/** For `<input accept>`: the browser's photo and video types plus the extensions it does not know (HEIC, RAW). */
export const ACCEPT = ['image/*', 'video/*', ...[...SUPPORTED_EXTENSIONS].map((e) => `.${e}`)].join(',')

/**
 * What cameras and computers put next to photos and videos: clip data, small copies, index files, folder settings.
 * Leaving them out is not a problem to report.
 */
const SIDE_FILES = new Set([
  'aae', 'bdm', 'bup', 'cif', 'cpi', 'ctg', 'dat', 'db', 'ds_store', 'ifo', 'ind', 'inf', 'ini', 'lrf', 'lrv', 'moff', 'modd',
  'mpl', 'ppn', 'rmd', 'sav', 'sidecar', 'smi', 'srt', 'thm', 'xml', 'xmp',
])

/**
 * `side-file`: belongs to a photo or video and is not one. `empty`: the browser says it has no bytes, which is also
 * what it says of a file it cannot get at. `unreadable`: the browser named it and would not hand it over.
 */
export type SkipReason = 'unsupported' | 'empty' | 'unreadable' | 'side-file'
/** `type` is the ending in capitals ("XML"), empty when there is none. */
export type SkippedFile = { name: string; reason: SkipReason; type: string }

const extensionOf = (name: string) => {
  const dot = name.lastIndexOf('.')
  return dot < 0 ? '' : name.slice(dot + 1).toLowerCase()
}

export const isVideoName = (name: string) => VIDEO.includes(extensionOf(name))

const skip = (file: File, reason: SkipReason): SkippedFile => ({ name: file.name, reason, type: extensionOf(file.name).toUpperCase() })

/** Splits files into those worth uploading and those skipped, with the reason. */
export function filterUploadable(inputs: UploadInput[]): { accepted: UploadInput[]; skipped: SkippedFile[] } {
  const accepted: UploadInput[] = []
  const skipped: SkippedFile[] = []
  for (const input of inputs) {
    const file = input instanceof File ? input : input.file
    const type = extensionOf(file.name)
    if (SIDE_FILES.has(type)) skipped.push(skip(file, 'side-file'))
    else if (!(input instanceof File) && input.unreadable) skipped.push(skip(file, 'unreadable'))
    else if (!SUPPORTED_EXTENSIONS.has(type)) skipped.push(skip(file, 'unsupported'))
    else if (file.size === 0) skipped.push(skip(file, 'empty'))
    else accepted.push(input)
  }
  return { accepted, skipped }
}

/** A photo or video without a byte in it. A second look may help: see `recheckEmpty`. */
export const isEmptyMedia = (input: UploadInput) => filterUploadable([input]).skipped[0]?.reason === 'empty'

/**
 * Looks a few times more at files that have no bytes: one that is still being copied, or that the system is still
 * fetching, may have some a moment later. (A file that was picked keeps the size it had then; a dropped one can be
 * asked for again.)
 */
export async function recheckEmpty(
  inputs: UploadInput[],
  { tries = 3, delayMs = 700 }: { tries?: number; delayMs?: number } = {},
): Promise<{ accepted: UploadInput[]; skipped: SkippedFile[] }> {
  let empty = inputs
  const accepted: UploadInput[] = []
  for (let i = 0; i < tries && empty.length > 0; i++) {
    await new Promise((resolve) => setTimeout(resolve, delayMs))
    const again = await Promise.all(
      empty.map(async (input) => {
        if (input instanceof File || !input.reread) return input
        const file = await input.reread().catch(() => null)
        return file ? { ...input, file } : input
      }),
    )
    empty = again.filter(isEmptyMedia)
    accepted.push(...again.filter((input) => !isEmptyMedia(input)))
  }
  return { accepted, skipped: filterUploadable(empty).skipped }
}

/** Files from `<input type=file>`; a folder pick has `webkitRelativePath` ("Trip/day1/a.jpg"). */
export function fromFileList(list: FileList | File[]): UploadInput[] {
  return Array.from(list, (file) => {
    const relativePath = (file as File & { webkitRelativePath?: string }).webkitRelativePath
    return relativePath ? { file, relativePath } : file
  })
}

/** Whether the browser can pick a whole folder with `<input webkitdirectory>`. */
export function supportsFolderPick(): boolean {
  return typeof document !== 'undefined' && 'webkitdirectory' in document.createElement('input')
}

/** True when a drag carries files (not text or a link), so the drop overlay shows only for uploads. */
export function dragHasFiles(dt: DataTransfer | null): boolean {
  return !!dt && Array.from(dt.types ?? []).includes('Files')
}

type FsEntry = {
  isFile: boolean
  isDirectory: boolean
  name: string
  fullPath: string
  file?: (ok: (file: File) => void, fail: (e: unknown) => void) => void
  createReader?: () => { readEntries: (ok: (entries: FsEntry[]) => void, fail: (e: unknown) => void) => void }
}

/** `fallback`: the same file from the drop's plain list, for when the entry cannot be read. */
async function walk(entry: FsEntry, out: UploadInput[], fallback: File | null = null): Promise<void> {
  if (entry.isFile && entry.file) {
    const reread = () => new Promise<File>((ok, fail) => entry.file!(ok, fail)).catch(() => null)
    const file = (await reread()) ?? fallback
    const relativePath = entry.fullPath.replace(/^\//, '')
    // Never left out in silence: a file the browser would not hand over is reported by name.
    out.push(file ? { file, relativePath, reread } : { file: new File([], entry.name), relativePath, unreadable: true })
  } else if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader()
    // readEntries returns at most ~100 entries per call: keep asking until it returns none.
    for (;;) {
      const batch = await new Promise<FsEntry[]>((ok, fail) => reader.readEntries(ok, fail)).catch(() => [])
      if (batch.length === 0) break
      for (const child of batch) await walk(child, out)
    }
  }
}

/**
 * The files of a drop, with folders opened. Entries must be taken from `items` synchronously, inside the drop event
 * (the browser empties the list afterwards), so call this from the handler and await the result.
 */
export function collectDropped(dt: DataTransfer): Promise<UploadInput[]> {
  const entries: Array<{ entry: FsEntry; file: File | null }> = []
  const plain: File[] = []
  for (const item of Array.from(dt.items ?? [])) {
    if (item.kind !== 'file') continue
    const entry = (item as DataTransferItem & { webkitGetAsEntry?: () => FsEntry | null }).webkitGetAsEntry?.()
    const file = item.getAsFile()
    if (entry) entries.push({ entry, file: entry.isFile ? file : null })
    else if (file) plain.push(file)
  }
  // The flat list, read now too: browsers without the entries API have only this.
  const flat = Array.from(dt.files ?? [])
  return (async () => {
    const out: UploadInput[] = [...plain]
    for (const { entry, file } of entries) await walk(entry, out, file)
    return out.length > 0 ? out : flat
  })()
}
