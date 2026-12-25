/**
 * What a sidecar says about a photo (OP-064): OpenPhotos' own JSON (server/README.md, "Export"), which has everything,
 * or the XMP that most other programs write, from which the date, the position, the keywords (as tags) and OpenPhotos'
 * own favorite are read.
 * Sidecars are files from anywhere, so nothing in them is trusted to have the right type.
 */
export type TakenAt = { local: string; tzOffsetMin: number | null; utc: string | null }
export type Location = { lat: number; lon: number; alt: number | null }

/** Only what the user had set: the server reads the rest from the photo itself. */
export type Facts = { favorite: boolean; takenAt: TakenAt | null; location: Location | null; locationRemoved: boolean; tags: string[] }

export const NO_FACTS: Facts = { favorite: false, takenAt: null, location: null, locationRemoved: false, tags: [] }

export type PhotoSidecar = {
  sha256: string | null
  fileName: string | null
  mime: string
  facts: Facts
  /** For a photo without a date of its own, the time that stood in for it; it has to be sent along again. */
  modified: number | null
}

export type AlbumMember = { sha256: string; position: string | null; addedAt: string | null; tie: number }

export type AlbumSidecar = {
  id: string
  name: string
  createdAt: string | null
  /** SHA-256 of the cover. */
  cover: string | null
  photos: AlbumMember[]
}

export type Manifest = { exportId: string; part: number; parts: number }

type Obj = Record<string, unknown>
const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v)
const text = (v: unknown) => (typeof v === 'string' && v !== '' ? v : null)
const number = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null)
const matching = (pattern: RegExp) => (v: unknown) => (typeof v === 'string' && pattern.test(v) ? v : null)
const sha = matching(/^[0-9a-f]{64}$/)
const uuid = matching(/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i)
const decimal = matching(/^-?\d+(\.\d+)?$/)
const wallClock = matching(/^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,6})?)?$/)
const instant = (v: unknown) => (typeof v === 'string' && /(Z|[+-]\d\d:\d\d)$/.test(v) && !Number.isNaN(Date.parse(v)) ? v : null)
const offsetOf = (v: number | null) => (v !== null && Number.isInteger(v) && v >= -720 && v <= 840 ? v : null)

/** Dates the file does not give itself, so they come from what the upload says. */
const WEAK_SOURCES = ['file-mtime', 'upload-time']

function takenAtOf(v: unknown): (TakenAt & { source: string | null }) | null {
  if (!isObj(v)) return null
  const local = wallClock(v.local)
  return local ? { local, tzOffsetMin: offsetOf(number(v.tzOffsetMin)), utc: instant(v.utc), source: text(v.source) } : null
}

function locationOf(lat: unknown, lon: unknown, alt: unknown): Location | null {
  const [y, x, z] = [number(lat), number(lon), number(alt)]
  if (y === null || x === null || Math.abs(y) > 90 || Math.abs(x) > 180) return null
  return { lat: y, lon: x, alt: z !== null && z >= -20_000 && z <= 100_000 ? z : null }
}

/** The server's limits (`api/imports.py`): of one photo, and characters of a name. */
const MAX_TAGS = 200
const MAX_TAG_NAME = 200

/** Names of tags as the server takes them. What is not a name, is too long or comes twice is left out. */
function tagsOf(values: unknown[]): string[] {
  const names = new Map<string, string>()
  for (const value of values) {
    if (typeof value !== 'string') continue
    // eslint-disable-next-line no-control-regex
    const name = value.normalize('NFC').replace(/\s+/g, ' ').replace(/[\u0000-\u001f\u007f-\u009f]|\p{Cs}/gu, '').trim()
    const same = name.toLowerCase()
    if (name && [...name].length <= MAX_TAG_NAME && !names.has(same)) names.set(same, name)
  }
  return [...names.values()].slice(0, MAX_TAGS)
}

export type JsonFile =
  | { kind: 'photo'; photo: PhotoSidecar }
  | { kind: 'album'; album: AlbumSidecar }
  | { kind: 'manifest'; manifest: Manifest }
  /** Made by a newer OpenPhotos than this one. */
  | { kind: 'newer' }

/** Null for JSON that is not OpenPhotos'. Throws on text that is no JSON at all. */
export function parseJson(content: string): JsonFile | null {
  const v: unknown = JSON.parse(content)
  if (!isObj(v) || typeof v.format !== 'string' || !v.format.startsWith('openphotos-')) return null
  if (v.version !== 1) return { kind: 'newer' }
  if (v.format === 'openphotos-photo') return { kind: 'photo', photo: photoOf(v) }
  if (v.format === 'openphotos-album') {
    const album = albumOf(v)
    return album && { kind: 'album', album }
  }
  if (v.format === 'openphotos-export') {
    const [exportId, part, parts] = [text(v.exportId), number(v.part), number(v.parts)]
    return exportId !== null && part !== null && parts !== null ? { kind: 'manifest', manifest: { exportId, part, parts } } : null
  }
  return null
}

function photoOf(v: Obj): PhotoSidecar {
  const taken = takenAtOf(v.takenAt)
  const own = takenAtOf(v.takenAtOriginal) ?? taken
  const place = isObj(v.location) ? v.location : {}
  const stoodIn = own?.source && WEAK_SOURCES.includes(own.source) ? own.utc : null
  return {
    sha256: sha(v.sha256),
    fileName: text(v.fileName),
    mime: text(v.mime) ?? '',
    facts: {
      favorite: v.favorite === true,
      takenAt: taken?.source === 'user' ? { local: taken.local, tzOffsetMin: taken.tzOffsetMin, utc: taken.utc } : null,
      location: place.source === 'user' ? locationOf(place.lat, place.lon, place.alt) : null,
      locationRemoved: v.locationRemoved === true,
      tags: tagsOf(Array.isArray(v.tags) ? v.tags : []),
    },
    modified: stoodIn ? Date.parse(stoodIn) : null,
  }
}

function albumOf(v: Obj): AlbumSidecar | null {
  const id = uuid(v.id)
  // The server counts characters, not UTF-16 units.
  const name = [...(text(v.name)?.trim() ?? '')].slice(0, 200).join('')
  if (!id || !name) return null
  const photos = (Array.isArray(v.photos) ? v.photos : []).flatMap((p: unknown): AlbumMember[] => {
    if (!isObj(p)) return []
    const sha256 = sha(p.sha256)
    const tie = number(p.tie) ?? 0
    if (!sha256) return []
    return [
      {
        sha256,
        position: decimal(p.position),
        addedAt: instant(p.addedAt),
        tie: Number.isInteger(tie) && tie > 0 ? Math.min(tie, 1e9) : 0,
      },
    ]
  })
  return { id, name, createdAt: instant(v.createdAt), cover: sha(v.cover), photos }
}

// --- XMP -------------------------------------------------------------------------------------------------------

const RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#'
const DC = 'http://purl.org/dc/elements/1.1/'
const EXIF = 'http://ns.adobe.com/exif/1.0/'
const PHOTOSHOP = 'http://ns.adobe.com/photoshop/1.0/'
const OPENPHOTOS = 'https://github.com/sagnik11/openphotos/ns/1.0/'

/** `15,29.4N` or `15,29,24N` (XMP's GPSCoordinate) in degrees. */
function degrees(value: string | null): number | null {
  const m = /^\s*(\d{1,3}),(\d{1,2}(?:\.\d+)?)(?:,(\d{1,2}(?:\.\d+)?))?\s*([NSEW])\s*$/i.exec(value ?? '')
  if (!m) return null
  const size = Number(m[1]) + Number(m[2]) / 60 + Number(m[3] ?? 0) / 3600
  return /[SW]/i.test(m[4]!) ? -size : size
}

function altitude(value: string | null, below: string | null): number | null {
  const m = /^\s*(\d+)(?:\/(\d+))?\s*$/.exec(value ?? '')
  if (!m || Number(m[2] ?? 1) === 0) return null
  const metres = Number(m[1]) / Number(m[2] ?? 1)
  return below?.trim() === '1' ? -metres : metres
}

/** A date in XMP: `2023-12-24T18:15:00.25+05:30`, with the zone left out where it is not known. */
function xmpDate(value: string | null): TakenAt | null {
  const m = /^\s*(\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?)\d*(Z|[+-]\d\d:\d\d)?\s*$/.exec(value ?? '')
  if (!m) return null
  const zone = m[2]
  const minutes = !zone ? null : zone === 'Z' ? 0 : Number(zone.slice(1, 3)) * 60 + Number(zone.slice(4, 6))
  return { local: m[1]!, tzOffsetMin: offsetOf(minutes !== null && zone!.startsWith('-') ? -minutes : minutes), utc: null }
}

/** Throws when the text is not XMP. */
export function parseXmp(content: string): Facts {
  const doc = new DOMParser().parseFromString(content.replace(/^\uFEFF/, '').trim(), 'application/xml')
  if (doc.getElementsByTagName('parsererror').length > 0) throw new Error('not XML')
  const parts = [...doc.getElementsByTagNameNS(RDF, 'Description')]
  if (parts.length === 0) throw new Error('not XMP')
  // A property is an attribute or an element of a Description, as the program that wrote it likes.
  const read = (ns: string, name: string): string | null => {
    for (const part of parts) {
      const child = [...part.children].find((c) => c.namespaceURI === ns && c.localName === name)
      const value = part.getAttributeNS(ns, name) || child?.textContent
      if (value) return value
    }
    return null
  }
  // The keywords are a list in it; a program that writes a single one as plain text means the same.
  const subjects = parts.flatMap((part) => [...part.children].filter((c) => c.namespaceURI === DC && c.localName === 'subject'))
  const keywords = subjects.flatMap((subject) => {
    const items = [...subject.getElementsByTagNameNS(RDF, 'li')]
    return (items.length ? items : [subject]).map((item) => item.textContent)
  })
  const [lat, lon] = [degrees(read(EXIF, 'GPSLatitude')), degrees(read(EXIF, 'GPSLongitude'))]
  return {
    favorite: read(OPENPHOTOS, 'Favorite') === 'True',
    takenAt: xmpDate(read(EXIF, 'DateTimeOriginal')) ?? xmpDate(read(PHOTOSHOP, 'DateCreated')),
    location: locationOf(lat, lon, altitude(read(EXIF, 'GPSAltitude'), read(EXIF, 'GPSAltitudeRef'))),
    locationRemoved: read(OPENPHOTOS, 'LocationRemoved') === 'True',
    tags: tagsOf(keywords),
  }
}
