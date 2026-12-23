/** Writes small ZIP files for tests, the way the server does (`sharing/zipstream.py`). Not imported by app code. */
export type FixtureOptions = {
  /** With the ZIP64 records a part of more than 4 GB has. */
  zip64?: boolean
  /** Names that are compressed, as other programs do. */
  deflate?: (path: string) => boolean
  comment?: string
}

const bytes = (n: number, size: 2 | 4 | 8) => {
  const view = new DataView(new ArrayBuffer(size))
  if (size === 2) view.setUint16(0, n, true)
  else if (size === 4) view.setUint32(0, n, true)
  else view.setBigUint64(0, BigInt(n), true)
  return new Uint8Array(view.buffer)
}

const join = (parts: Uint8Array[]) => {
  const out = new Uint8Array(parts.reduce((sum, p) => sum + p.length, 0))
  let at = 0
  for (const part of parts) {
    out.set(part, at)
    at += part.length
  }
  return out
}

async function deflated(data: Uint8Array): Promise<Uint8Array> {
  const stream = new CompressionStream('deflate-raw')
  const writer = stream.writable.getWriter()
  void writer.write(data as Uint8Array<ArrayBuffer>)
  void writer.close()
  const parts: Uint8Array[] = []
  const reader = stream.readable.getReader()
  for (let next = await reader.read(); !next.done; next = await reader.read()) parts.push(next.value)
  return join(parts)
}

const MAX32 = 0xffffffff
// 2024-05-01 09:03:06
const DOS_TIME = (9 << 11) | (3 << 5) | 3
const DOS_DATE = ((2024 - 1980) << 9) | (5 << 5) | 1

export async function makeZip(files: Record<string, string | Uint8Array>, options: FixtureOptions = {}): Promise<Uint8Array<ArrayBuffer>> {
  const { zip64 = false, deflate = () => false, comment = '' } = options
  const utf8 = new TextEncoder()
  const body: Uint8Array[] = []
  const directory: Uint8Array[] = []
  let offset = 0
  const push = (...parts: Uint8Array[]) => {
    for (const part of parts) {
      body.push(part)
      offset += part.length
    }
  }
  const entries = Object.entries(files)
  for (const [path, content] of entries) {
    const name = utf8.encode(path)
    const data = typeof content === 'string' ? utf8.encode(content) : content
    const packed = deflate(path) ? await deflated(data) : data
    // Bit 3: the sizes come after the data; bit 11: names in UTF-8.
    const head = [bytes(zip64 ? 45 : 20, 2), bytes(0x0808, 2), bytes(deflate(path) ? 8 : 0, 2), bytes(DOS_TIME, 2), bytes(DOS_DATE, 2)]
    const start = offset
    const localExtra = zip64 ? join([bytes(1, 2), bytes(16, 2), bytes(0, 8), bytes(0, 8)]) : new Uint8Array()
    const unknown = zip64 ? MAX32 : 0
    push(bytes(0x04034b50, 4), ...head, bytes(0, 4), bytes(unknown, 4), bytes(unknown, 4))
    push(bytes(name.length, 2), bytes(localExtra.length, 2), name, localExtra, packed)
    const width = zip64 ? 8 : 4
    push(bytes(0x08074b50, 4), bytes(0, 4), bytes(packed.length, width), bytes(data.length, width))
    const extra = zip64 ? join([bytes(1, 2), bytes(24, 2), bytes(data.length, 8), bytes(packed.length, 8), bytes(start, 8)]) : new Uint8Array()
    const shown = (n: number) => bytes(zip64 ? MAX32 : n, 4)
    directory.push(
      join([
        bytes(0x02014b50, 4), bytes(45, 2), ...head, bytes(0, 4), shown(packed.length), shown(data.length),
        bytes(name.length, 2), bytes(extra.length, 2), bytes(0, 2), bytes(0, 2), bytes(0, 2), bytes(0, 4), shown(start), name, extra,
      ]),
    )
  }
  const start = offset
  push(...directory)
  const size = offset - start
  if (zip64) {
    const end = offset
    push(bytes(0x06064b50, 4), bytes(44, 8), bytes(45, 2), bytes(45, 2), bytes(0, 4), bytes(0, 4))
    push(bytes(entries.length, 8), bytes(entries.length, 8), bytes(size, 8), bytes(start, 8))
    push(bytes(0x07064b50, 4), bytes(0, 4), bytes(end, 8), bytes(1, 4))
  }
  const count = bytes(zip64 ? 0xffff : entries.length, 2)
  push(bytes(0x06054b50, 4), bytes(0, 2), bytes(0, 2), count, count, bytes(zip64 ? MAX32 : size, 4), bytes(zip64 ? MAX32 : start, 4))
  push(bytes(comment.length, 2), utf8.encode(comment))
  return join(body) as Uint8Array<ArrayBuffer>
}

type Obj = Record<string, unknown>

/** A sidecar as the server writes it. */
export const photoJson = (sha256: string, over: Obj = {}): string =>
  JSON.stringify({
    format: 'openphotos-photo',
    version: 1,
    sha256,
    fileName: 'IMG_1.jpg',
    mime: 'image/jpeg',
    favorite: false,
    takenAt: { local: '2023-12-24T18:15:00', tzOffsetMin: 330, utc: '2023-12-24T12:45:00Z', source: 'exif-original', confidence: 'high' },
    takenAtOriginal: null,
    location: { lat: 15.49, lon: 73.82, alt: null, source: 'exif' },
    locationRemoved: false,
    ...over,
  })

export const albumJson = (id: string, name: string, photos: Obj[], over: Obj = {}): string =>
  JSON.stringify({ format: 'openphotos-album', version: 1, id, name, createdAt: '2024-01-01T00:00:00Z', cover: null, photos, ...over })

export const manifestJson = (part: number, parts: number, exportId = 'e1'): string =>
  JSON.stringify({ format: 'openphotos-export', version: 1, exportId, part, parts, photos: [] })
