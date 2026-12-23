import { createHash, randomBytes } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import type { Browser } from '@playwright/test'

// Test media, made on the spot (nothing binary is committed). Pictures are drawn on a canvas and encoded by
// the browser; the EXIF block and the RAW container are written byte by byte, after server/tests/media/rawkit.py.

type Value =
  | { type: 'ascii'; value: string }
  | { type: 'short'; value: number[] }
  | { type: 'long'; value: number[] }
  | { type: 'rational'; value: Array<[number, number]> }
type Entries = Record<number, Value>

const TYPE_ID = { ascii: 2, short: 3, long: 4, rational: 5 } as const

function encode(v: Value): { count: number; data: Buffer } {
  switch (v.type) {
    case 'ascii': {
      const data = Buffer.from(`${v.value}\0`, 'latin1')
      return { count: data.length, data }
    }
    case 'short': {
      const data = Buffer.alloc(v.value.length * 2)
      v.value.forEach((n, i) => data.writeUInt16LE(n, i * 2))
      return { count: v.value.length, data }
    }
    case 'long': {
      const data = Buffer.alloc(v.value.length * 4)
      v.value.forEach((n, i) => data.writeUInt32LE(n, i * 4))
      return { count: v.value.length, data }
    }
    case 'rational': {
      const data = Buffer.alloc(v.value.length * 8)
      v.value.forEach(([a, b], i) => {
        data.writeUInt32LE(a, i * 8)
        data.writeUInt32LE(b, i * 8 + 4)
      })
      return { count: v.value.length, data }
    }
  }
}

/** One little-endian TIFF IFD placed at `at` (an offset from the start of the TIFF header); values that do not fit in 4 bytes follow it. */
function ifd(entries: Entries, at: number): Buffer {
  const tags = Object.keys(entries)
    .map(Number)
    .sort((a, b) => a - b)
  const table = Buffer.alloc(2 + tags.length * 12 + 4)
  table.writeUInt16LE(tags.length, 0)
  const extra: Buffer[] = []
  let extraAt = at + table.length
  tags.forEach((tag, i) => {
    const value = entries[tag]!
    const { count, data } = encode(value)
    const o = 2 + i * 12
    table.writeUInt16LE(tag, o)
    table.writeUInt16LE(TYPE_ID[value.type], o + 2)
    table.writeUInt32LE(count, o + 4)
    if (data.length <= 4) {
      data.copy(table, o + 8)
    } else {
      table.writeUInt32LE(extraAt, o + 8)
      const padded = data.length % 2 ? Buffer.concat([data, Buffer.alloc(1)]) : data
      extra.push(padded)
      extraAt += padded.length
    }
  })
  return Buffer.concat([table, ...extra])
}

/** The TIFF block of a minimal EXIF: IFD0 (make, model, pointer) and an Exif IFD with DateTimeOriginal. */
function exifTiff(taken: string): Buffer {
  const header = Buffer.from([0x49, 0x49, 0x2a, 0x00, 8, 0, 0, 0])
  const ifd0Entries = (exifAt: number): Entries => ({
    0x010f: { type: 'ascii', value: 'OpenPhotos' },
    0x0110: { type: 'ascii', value: 'E2E Camera' },
    0x8769: { type: 'long', value: [exifAt] },
  })
  const ifd0Size = ifd(ifd0Entries(0), 8).length
  const exif = ifd({ 0x9003: { type: 'ascii', value: taken }, 0x9004: { type: 'ascii', value: taken } }, 8 + ifd0Size)
  return Buffer.concat([header, ifd(ifd0Entries(8 + ifd0Size), 8), exif])
}

/** Inserts an EXIF APP1 segment (DateTimeOriginal `taken`, "YYYY:MM:DD HH:MM:SS") right after SOI. */
export function withExifDate(jpeg: Buffer, taken: string): Buffer {
  const body = Buffer.concat([Buffer.from('Exif\0\0', 'latin1'), exifTiff(taken)])
  const head = Buffer.alloc(4)
  head.writeUInt16BE(0xffe1, 0)
  head.writeUInt16BE(body.length + 2, 2)
  return Buffer.concat([jpeg.subarray(0, 2), head, body, jpeg.subarray(2)])
}

/**
 * A NEF-shaped TIFF file: IFD0 with a thumbnail, an Exif IFD, a SubIFD with the "sensor data" and a SubIFD with
 * the full-size JPEG preview. The sensor data is noise, so LibRaw cannot develop it and the server takes the
 * preview (the embedded-JPEG path of server/README.md, "RAW"). The IFDs are written last, so keep `sensorBytes`
 * small: the server reads metadata from the first 2 MiB of a file.
 */
export function makeNef(preview: { jpeg: Buffer; width: number; height: number }, thumb: Buffer, taken: string, sensorBytes: number): Buffer {
  const sensor = randomBytes(sensorBytes)
  const chunks: Buffer[] = [Buffer.from([0x49, 0x49, 0x2a, 0x00, 0, 0, 0, 0])]
  const size = () => chunks.reduce((n, c) => n + c.length, 0)
  const put = (b: Buffer) => {
    const at = size()
    chunks.push(b)
    return at
  }
  const thumbAt = put(thumb)
  const previewAt = put(preview.jpeg)
  const sensorAt = put(sensor)
  const exifAt = size()
  put(
    ifd(
      {
        0x829a: { type: 'rational', value: [[1, 250]] },
        0x829d: { type: 'rational', value: [[28, 10]] },
        0x8827: { type: 'short', value: [400] },
        0x9003: { type: 'ascii', value: taken },
        0x920a: { type: 'rational', value: [[50, 1]] },
        0xa002: { type: 'long', value: [6048] },
        0xa003: { type: 'long', value: [4024] },
        0xa434: { type: 'ascii', value: 'AF-S NIKKOR 50mm f/1.8G' },
      },
      exifAt,
    ),
  )
  const sub0At = size()
  put(
    ifd(
      {
        0x00fe: { type: 'long', value: [0] },
        0x0100: { type: 'long', value: [6048] },
        0x0101: { type: 'long', value: [4024] },
        0x0103: { type: 'short', value: [1] },
        0x0106: { type: 'short', value: [32803] },
        0x0111: { type: 'long', value: [sensorAt] },
        0x0117: { type: 'long', value: [sensorBytes] },
      },
      sub0At,
    ),
  )
  const sub1At = size()
  put(
    ifd(
      {
        0x00fe: { type: 'long', value: [1] },
        0x0100: { type: 'long', value: [preview.width] },
        0x0101: { type: 'long', value: [preview.height] },
        0x0103: { type: 'short', value: [7] },
        0x0106: { type: 'short', value: [6] },
        0x0111: { type: 'long', value: [previewAt] },
        0x0117: { type: 'long', value: [preview.jpeg.length] },
      },
      sub1At,
    ),
  )
  const ifd0At = size()
  put(
    ifd(
      {
        0x0100: { type: 'long', value: [160] },
        0x0101: { type: 'long', value: [120] },
        0x010f: { type: 'ascii', value: 'NIKON CORPORATION' },
        0x0110: { type: 'ascii', value: 'NIKON D850' },
        0x0112: { type: 'short', value: [1] },
        0x0132: { type: 'ascii', value: taken },
        0x014a: { type: 'long', value: [sub0At, sub1At] },
        0x0201: { type: 'long', value: [thumbAt] },
        0x0202: { type: 'long', value: [thumb.length] },
        0x8769: { type: 'long', value: [exifAt] },
      },
      ifd0At,
    ),
  )
  const out = Buffer.concat(chunks)
  out.writeUInt32LE(ifd0At, 4)
  return out
}

/** Draws a picture on a canvas in the browser and returns its JPEG bytes. */
export async function renderJpeg(browser: Browser, width: number, height: number, hue: number, label: string): Promise<Buffer> {
  const page = await browser.newPage()
  try {
    await page.goto('about:blank')
    const base64 = await page.evaluate(
      async ({ width, height, hue, label }) => {
        const canvas = document.createElement('canvas')
        canvas.width = width
        canvas.height = height
        const g = canvas.getContext('2d')!
        const sky = g.createLinearGradient(0, 0, width, height)
        sky.addColorStop(0, `hsl(${hue}, 80%, 55%)`)
        sky.addColorStop(1, `hsl(${(hue + 70) % 360}, 70%, 25%)`)
        g.fillStyle = sky
        g.fillRect(0, 0, width, height)
        for (let i = 0; i < 40; i++) {
          g.fillStyle = `hsla(${(hue + i * 9) % 360}, 70%, 60%, 0.35)`
          g.beginPath()
          g.arc(((i * 977) % width) | 0, ((i * 613) % height) | 0, 20 + ((i * 37) % Math.max(40, height / 6)), 0, Math.PI * 2)
          g.fill()
        }
        g.fillStyle = 'white'
        g.font = `bold ${Math.round(height / 8)}px sans-serif`
        g.fillText(label, width / 20, height / 2)
        const blob = await new Promise<Blob>((resolve, reject) =>
          canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('toBlob failed'))), 'image/jpeg', 0.88),
        )
        const url = await new Promise<string>((resolve) => {
          const reader = new FileReader()
          reader.onload = () => resolve(String(reader.result))
          reader.readAsDataURL(blob)
        })
        return url.slice(url.indexOf(',') + 1)
      },
      { width, height, hue, label },
    )
    const jpeg = Buffer.from(base64, 'base64')
    if (jpeg[0] !== 0xff || jpeg[1] !== 0xd8) throw new Error('the browser did not produce a JPEG')
    return jpeg
  } finally {
    await page.close()
  }
}

export const sha256 = (data: Buffer | string): string => {
  const hash = createHash('sha256')
  hash.update(typeof data === 'string' ? readFileSync(data) : data)
  return hash.digest('hex')
}

export type Upload = {
  /** File name as uploaded. */
  name: string
  path: string
  sha256: string
  bytes: number
}

export type Media = {
  dir: string
  /** JPEG with an EXIF capture date of 15 July 2023. */
  exifJpeg: Upload
  /** A RAW and a JPEG of one shot (same stem, same capture time): the server pairs them. */
  rawPair: { raw: Upload; jpeg: Upload; stem: string }
  video: Upload
  /** A JPEG followed by enough bytes to make the file 60 MiB or more. */
  large: Upload
  png: Upload
  all: Upload[]
}

export const EXIF_JPEG_TAKEN = '2023:07:15 10:20:30'
export const LARGE_BYTES = 61 * 1024 * 1024

function file(dir: string, name: string, data: Buffer): Upload {
  const path = join(dir, name)
  writeFileSync(path, data)
  return { name, path, sha256: sha256(data), bytes: data.length }
}

/** What video cameras write: two files the server can open, and two it has no decoder for. */
export function makeCameraFiles(dir: string, clips: { clip: string; mxf: string; mpg: string }): { opened: Upload[]; stored: Upload[] } {
  // A sound MOV whose codec has a name (Blackmagic RAW's) that ffmpeg knows nothing about.
  const strange = Buffer.from(readFileSync(clips.clip).toString('latin1').replaceAll('avc1', 'brxq'), 'latin1')
  const r3d = Buffer.concat([Buffer.from([0, 0, 1, 0]), Buffer.from('RED2'), randomBytes(3 * 1024 * 1024)])
  return {
    opened: [file(dir, 'C0001.MXF', readFileSync(clips.mxf)), file(dir, 'MOV001.MPG', readFileSync(clips.mpg))],
    stored: [file(dir, 'A001_C001.mov', strange), file(dir, 'A002_C002.R3D', r3d)],
  }
}

export async function makeMedia(browser: Browser, dir: string, clipPath: string, pngPath: string): Promise<Media> {
  mkdirSync(dir, { recursive: true })
  const exifJpeg = file(dir, 'sunset-exif.jpg', withExifDate(await renderJpeg(browser, 1600, 1067, 20, 'sunset'), EXIF_JPEG_TAKEN))

  const taken = '2024:06:01 12:30:45'
  const stem = 'DSC_0100'
  const preview = { jpeg: await renderJpeg(browser, 2400, 1600, 200, 'raw preview'), width: 2400, height: 1600 }
  const thumb = await renderJpeg(browser, 160, 120, 200, 'thumb')
  const raw = file(dir, `${stem}.NEF`, makeNef(preview, thumb, taken, 256 * 1024))
  const pairedJpeg = file(dir, `${stem}.JPG`, withExifDate(await renderJpeg(browser, 1600, 1067, 200, 'pair'), taken))

  const video = file(dir, 'clip.mp4', readFileSync(clipPath))

  // The picture, then random bytes: decoders stop at the end-of-image marker, the upload moves 61 MiB.
  const head = await renderJpeg(browser, 1200, 800, 300, 'large')
  const large = file(dir, 'big-scan.jpg', Buffer.concat([head, randomBytes(LARGE_BYTES - head.length)]))

  const png = file(dir, 'forest.png', readFileSync(pngPath))
  return { dir, exifJpeg, rawPair: { raw, jpeg: pairedJpeg, stem }, video, large, png, all: [exifJpeg, raw, pairedJpeg, video, large, png] }
}
