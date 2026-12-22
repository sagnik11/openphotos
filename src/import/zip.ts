/**
 * Reads ZIP files that lie on the user's disk (OP-064) without loading them: only the directory at the end is read, and
 * a stored file (all of OpenPhotos' own exports) is a slice of the archive, so a 10 GB part costs no memory. ZIP64 is
 * read too. Compressed entries are unpacked in memory, so only small ones are: the sidecars of an archive that was
 * packed again with another program.
 */
export type ZipFailure = 'not-zip' | 'incomplete' | 'unsupported'

export class ZipError extends Error {
  readonly reason: ZipFailure
  constructor(reason: ZipFailure) {
    super(reason)
    this.name = 'ZipError'
    this.reason = reason
  }
}

export type ZipEntry = {
  path: string
  size: number
  /** Milliseconds; ZIP files give the wall clock of whoever packed them. */
  modified: number
  /** False when it is compressed, which makes opening it cost its size in memory. */
  stored: boolean
  open: () => Promise<Blob>
}

const END = 0x06054b50
const LOCATOR64 = 0x07064b50
const END64 = 0x06064b50
const CENTRAL = 0x02014b50
const LOCAL = 0x04034b50
const MAX16 = 0xffff
const MAX32 = 0xffffffff
/** The end record is 22 bytes and may be followed by a comment. */
const TAIL = 22 + MAX16
const MAX_DIRECTORY = 512 * 1024 * 1024

async function view(blob: Blob, start: number, length: number): Promise<DataView> {
  const buffer = await blob.slice(start, start + length).arrayBuffer()
  if (buffer.byteLength < length) throw new ZipError('incomplete')
  return new DataView(buffer)
}

const big = (v: DataView, at: number) => Number(v.getBigUint64(at, true))

/** MS-DOS date and time (two-second steps), read as local time like other programs do. */
function dosTime(time: number, date: number): number {
  return new Date(1980 + (date >> 9), ((date >> 5) & 15) - 1, date & 31, time >> 11, (time >> 5) & 63, (time & 31) * 2).getTime()
}

type Directory = { count: number; size: number; offset: number }

async function findDirectory(zip: Blob): Promise<Directory> {
  if (zip.size < 4) throw new ZipError('not-zip')
  const start = (await view(zip, 0, 4)).getUint32(0, true)
  if (start !== LOCAL && start !== END) throw new ZipError('not-zip')
  const tailAt = Math.max(0, zip.size - TAIL)
  const tail = await view(zip, tailAt, zip.size - tailAt)
  let at = tail.byteLength - 22
  while (at >= 0 && !(tail.getUint32(at, true) === END && at + 22 + tail.getUint16(at + 20, true) === tail.byteLength)) at--
  // It starts like a ZIP and has no end: a download that broke off.
  if (at < 0) throw new ZipError('incomplete')
  const directory = { count: tail.getUint16(at + 10, true), size: tail.getUint32(at + 12, true), offset: tail.getUint32(at + 16, true) }
  if (directory.count !== MAX16 && directory.size !== MAX32 && directory.offset !== MAX32) return directory
  const locatorAt = tailAt + at - 20
  if (locatorAt < 0) return directory
  const locator = await view(zip, locatorAt, 20)
  if (locator.getUint32(0, true) !== LOCATOR64) return directory
  const end64 = await view(zip, big(locator, 8), 56)
  if (end64.getUint32(0, true) !== END64) throw new ZipError('incomplete')
  return { count: big(end64, 32), size: big(end64, 40), offset: big(end64, 48) }
}

/** The sizes and the place of an entry, with the ZIP64 field where the record points to it. */
function wide(v: DataView, at: number, extraAt: number, extraLength: number) {
  let packed = v.getUint32(at + 20, true)
  let size = v.getUint32(at + 24, true)
  let offset = v.getUint32(at + 42, true)
  for (let p = extraAt; p + 4 <= extraAt + extraLength; ) {
    const id = v.getUint16(p, true)
    const length = v.getUint16(p + 2, true)
    if (id === 1) {
      const end = Math.min(p + 4 + length, extraAt + extraLength)
      let field = p + 4
      const next = () => {
        if (field + 8 > end) throw new ZipError('incomplete')
        field += 8
        return big(v, field - 8)
      }
      if (size === MAX32) size = next()
      if (packed === MAX32) packed = next()
      if (offset === MAX32) offset = next()
    }
    p += 4 + length
  }
  return { packed, size, offset }
}

async function unpack(blob: Blob): Promise<Blob> {
  const packed = new Response(await blob.arrayBuffer()).body!
  return new Response(packed.pipeThrough(new DecompressionStream('deflate-raw'))).blob()
}

/** The files in an archive, in its order. Throws `ZipError`. */
export async function readZip(zip: Blob): Promise<ZipEntry[]> {
  const directory = await findDirectory(zip)
  if (directory.size > MAX_DIRECTORY) throw new ZipError('unsupported')
  const v = await view(zip, directory.offset, directory.size)
  const entries: ZipEntry[] = []
  const utf8 = new TextDecoder()
  let at = 0
  for (let i = 0; i < directory.count; i++) {
    if (at + 46 > v.byteLength || v.getUint32(at, true) !== CENTRAL) throw new ZipError('incomplete')
    const flags = v.getUint16(at + 8, true)
    const method = v.getUint16(at + 10, true)
    const modified = dosTime(v.getUint16(at + 12, true), v.getUint16(at + 14, true))
    const nameLength = v.getUint16(at + 28, true)
    const extraLength = v.getUint16(at + 30, true)
    const next = at + 46 + nameLength + extraLength + v.getUint16(at + 32, true)
    if (next > v.byteLength) throw new ZipError('incomplete')
    const path = utf8.decode(new Uint8Array(v.buffer, v.byteOffset + at + 46, nameLength)).replaceAll('\\', '/')
    const { packed, size, offset } = wide(v, at, at + 46 + nameLength, extraLength)
    at = next
    if (path.endsWith('/')) continue
    if (flags & 1 || (method !== 0 && method !== 8)) throw new ZipError('unsupported')
    entries.push({
      path,
      size,
      modified,
      stored: method === 0,
      open: async () => {
        // The name and the extra field may be longer or shorter here than in the directory.
        const local = await view(zip, offset, 30)
        if (local.getUint32(0, true) !== LOCAL) throw new ZipError('incomplete')
        const start = offset + 30 + local.getUint16(26, true) + local.getUint16(28, true)
        if (start + packed > zip.size) throw new ZipError('incomplete')
        const data = zip.slice(start, start + packed)
        return method === 0 ? data : unpack(data)
      },
    })
  }
  return entries
}
