import type { UploadInput } from './engine'

// The server decides a file's type by its extension (server/README.md, "Uploads"), so the client filters the same way.
const PHOTO = ['jpg', 'jpeg', 'jpe', 'jfif', 'png', 'gif', 'webp', 'tif', 'tiff', 'heic', 'heif', 'avif']
const RAW = [
  'dng', 'cr2', 'cr3', 'crw', 'nef', 'nrw', 'arw', 'srf', 'sr2', 'raf', 'orf', 'rw2', 'rwl', 'pef', 'srw', 'x3f',
  '3fr', 'iiq', 'erf', 'kdc', 'dcr', 'mrw', 'mos',
]
const VIDEO = ['mp4', 'm4v', 'mov', 'mkv', 'webm', 'avi', 'mts', 'm2ts', '3gp', '3g2']

export const SUPPORTED_EXTENSIONS: ReadonlySet<string> = new Set([...PHOTO, ...RAW, ...VIDEO])

/** For `<input accept>`: the browser's photo and video types plus the extensions it does not know (HEIC, RAW). */
export const ACCEPT = ['image/*', 'video/*', ...[...SUPPORTED_EXTENSIONS].map((e) => `.${e}`)].join(',')

export type SkipReason = 'unsupported' | 'empty'
export type SkippedFile = { name: string; reason: SkipReason }

const extensionOf = (name: string) => {
  const dot = name.lastIndexOf('.')
  return dot < 0 ? '' : name.slice(dot + 1).toLowerCase()
}

/** Splits files into those worth uploading and those skipped, with the reason. */
export function filterUploadable(inputs: UploadInput[]): { accepted: UploadInput[]; skipped: SkippedFile[] } {
  const accepted: UploadInput[] = []
  const skipped: SkippedFile[] = []
  for (const input of inputs) {
    const file = input instanceof File ? input : input.file
    if (!SUPPORTED_EXTENSIONS.has(extensionOf(file.name))) skipped.push({ name: file.name, reason: 'unsupported' })
    else if (file.size === 0) skipped.push({ name: file.name, reason: 'empty' })
    else accepted.push(input)
  }
  return { accepted, skipped }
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

async function walk(entry: FsEntry, out: UploadInput[]): Promise<void> {
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((ok, fail) => entry.file!(ok, fail)).catch(() => null)
    if (file) out.push({ file, relativePath: entry.fullPath.replace(/^\//, '') })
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
  const entries: FsEntry[] = []
  const plain: File[] = []
  for (const item of Array.from(dt.items ?? [])) {
    if (item.kind !== 'file') continue
    const entry = (item as DataTransferItem & { webkitGetAsEntry?: () => FsEntry | null }).webkitGetAsEntry?.()
    if (entry) entries.push(entry)
    else {
      const file = item.getAsFile()
      if (file) plain.push(file)
    }
  }
  // The flat list, read now too: browsers without the entries API have only this, and it is the fallback
  // when an entry cannot be read.
  const flat = Array.from(dt.files ?? [])
  return (async () => {
    const out: UploadInput[] = [...plain]
    for (const entry of entries) await walk(entry, out)
    return out.length > 0 ? out : flat
  })()
}
