import { describe, expect, it, vi, type Mock } from 'vitest'
import { ApiError } from '../api/http'
import { transferActivity } from '../export/activity'
import { UploadEngine } from '../upload/engine'
import { FakeHasher, FakeTransport } from '../upload/fakes'
import { MemoryQueueStore } from '../upload/queueStore'
import { TransportError } from '../upload/transport'
import { albumParts, factsFor, type ImportApi } from './api'
import { ImportRunner, type ImportState } from './runner'
import { scan, type ImportPhoto, type Scan } from './scan'
import { NO_FACTS, parseJson, parseXmp } from './sidecars'
import { readZip } from './zip'
import { albumJson, makeZip, manifestJson, photoJson, type FixtureOptions } from './zipFixture'

const sha = (n: number) => String(n).padStart(64, '0')
const ALBUM = '01a29ec7-cd72-7e4d-a27b-7b20d131982d'
const zipFile = async (files: Record<string, string>, name = 'export.zip', options?: FixtureOptions) => new File([await makeZip(files, options)], name)
const onDisk = (path: string, content: string, lastModified = 1_700_000_000_000) =>
  Object.assign(new File([content], path.slice(path.lastIndexOf('/') + 1), { lastModified }), { webkitRelativePath: path })
const look = (files: File[]) => scan(files, new AbortController().signal)

describe('readZip', () => {
  const files = { 'root/a.txt': 'hello', 'root/Müller/日本.jpg': 'picture', 'root/empty.json': '' }

  it.each([
    ['as the server writes it', {}],
    ['with ZIP64 records', { zip64: true }],
    ['compressed', { deflate: () => true }],
    ['with a comment', { comment: 'packed by someone' }],
  ] satisfies [string, FixtureOptions][])('reads an archive %s', async (_, options) => {
    const entries = await readZip(await zipFile(files, 'x.zip', options))
    expect(entries.map((e) => [e.path, e.size])).toEqual([['root/a.txt', 5], ['root/Müller/日本.jpg', 7], ['root/empty.json', 0]])
    expect(await Promise.all(entries.map(async (e) => (await e.open()).text()))).toEqual(['hello', 'picture', ''])
    expect(new Date(entries[0]!.modified)).toEqual(new Date(2024, 4, 1, 9, 3, 6))
    expect(entries[0]!.stored).toBe(!('deflate' in options))
  })

  it('says when a download broke off, wherever it did', async () => {
    const whole = await makeZip(files)
    for (const length of [whole.length - 1, whole.length - 30, 60]) {
      await expect(readZip(new Blob([whole.slice(0, length)]))).rejects.toMatchObject({ reason: 'incomplete' })
    }
    await expect(readZip(new Blob(['<html>signed out</html>']))).rejects.toMatchObject({ reason: 'not-zip' })
    await expect(readZip(new Blob([]))).rejects.toMatchObject({ reason: 'not-zip' })
  })
})

describe('sidecars', () => {
  const photo = (over: Record<string, unknown>) => {
    const found = parseJson(photoJson(sha(1), over))
    return found?.kind === 'photo' ? found.photo : null
  }

  it('takes from OpenPhotos JSON only what the user had set', () => {
    expect(photo({})).toEqual({ sha256: sha(1), fileName: 'IMG_1.jpg', mime: 'image/jpeg', facts: NO_FACTS, modified: null })
    const takenAt = { local: '1987-06-05T04:03:02', tzOffsetMin: null, utc: null, source: 'user' }
    const facts = photo({ favorite: true, takenAt, location: { lat: 1, lon: 2, alt: 3, source: 'user' } })!.facts
    expect(facts).toEqual({
      favorite: true,
      takenAt: { local: '1987-06-05T04:03:02', tzOffsetMin: null, utc: null },
      location: { lat: 1, lon: 2, alt: 3 },
      locationRemoved: false,
      tags: [],
    })
    expect(photo({ location: null, locationRemoved: true })!.facts.locationRemoved).toBe(true)
  })

  it('leaves the names of people alone', () => {
    expect(photo({ people: ['Ann'] })).toEqual(photo({}))
    const names = '<e:PersonInImage xmlns:e="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"><rdf:Bag><rdf:li>Ann</rdf:li></rdf:Bag></e:PersonInImage>'
    expect(parseXmp(xmp(names))).toEqual(NO_FACTS)
  })

  it('keeps the time that stood in for a missing date, also behind a corrected one', () => {
    const weak = { local: '2019-03-04T05:06:07', tzOffsetMin: null, utc: '2019-03-04T05:06:07Z', source: 'file-mtime' }
    expect(photo({ takenAt: weak })!.modified).toBe(Date.UTC(2019, 2, 4, 5, 6, 7))
    expect(photo({ takenAt: { ...weak, source: 'user' }, takenAtOriginal: weak })!.modified).toBe(Date.UTC(2019, 2, 4, 5, 6, 7))
  })

  it('does not trust the types in a sidecar', () => {
    const odd = photo({ favorite: 'yes', fileName: 7, takenAt: { local: 'soon', source: 'user' }, location: { lat: 95, lon: 0, source: 'user' } })
    expect(odd).toMatchObject({ fileName: null, facts: NO_FACTS })
    expect(parseJson('{"some": "json"}')).toBeNull()
    expect(parseJson('[1]')).toBeNull()
    expect(parseJson('{"format": "openphotos-photo", "version": 2}')).toEqual({ kind: 'newer' })
    expect(() => parseJson('{')).toThrow()
    const album = parseJson(albumJson(ALBUM, 'A', [{ sha256: 'x' }, { sha256: sha(1), position: 'NaN', addedAt: 'never', tie: -4 }]))
    expect(album).toMatchObject({ album: { photos: [{ sha256: sha(1), position: null, addedAt: null, tie: 0 }] } })
  })

  it('takes the tags of a sidecar as the server will', () => {
    const tags = (value: unknown) => photo({ tags: value })!.facts.tags
    expect(tags(['Beach', '  Goa \n 2024 ', 'beach', '', 7, null, 'x'.repeat(201), '\u00fc'.repeat(200)])).toEqual(['Beach', 'Goa 2024', '\u00fc'.repeat(200)])
    expect(tags(['\ud800', 'a\udc00b', '\u{1f3d6}'])).toEqual(['ab', '\u{1f3d6}'])
    expect(tags('Beach')).toEqual([])
    expect(tags(Array.from({ length: 300 }, (_, i) => `t${i}`))).toHaveLength(200)
    expect(factsFor('a1', { ...NO_FACTS, tags: ['Beach'] })).toEqual({ assetId: 'a1', tags: ['Beach'] })
    expect(factsFor('a1', NO_FACTS)).toBeNull()
  })

  const xmp = (inner: string, attributes = '') => `<?xpacket begin="\uFEFF" id="W5M0MpCehiHzreSzNTczkc9d"?>
    <x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about="" xmlns:exif="http://ns.adobe.com/exif/1.0/" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
      xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:openphotos="https://github.com/sagnik11/openphotos/ns/1.0/" ${attributes}>${inner}</rdf:Description>
    </rdf:RDF></x:xmpmeta><?xpacket end="w"?>`

  it('reads the date and position of an XMP file, written as attributes or as elements', () => {
    const attributes = xmp(
      '',
      `exif:DateTimeOriginal="2023-12-24T18:15:00-03:30" exif:GPSLatitude="15,29.4000000N" exif:GPSLongitude="73,49.2W"
       exif:GPSAltitude="12500/1000" exif:GPSAltitudeRef="1" openphotos:Favorite="True"`,
    )
    const facts = parseXmp(attributes)
    expect(facts.takenAt).toEqual({ local: '2023-12-24T18:15:00', tzOffsetMin: -210, utc: null })
    expect(facts.favorite).toBe(true)
    expect(facts.location!.lat).toBeCloseTo(15.49, 9)
    expect(facts.location!.lon).toBeCloseTo(-73.82, 9)
    expect(facts.location!.alt).toBe(-12.5)

    const elements = parseXmp(xmp('<photoshop:DateCreated>2020-02-03T04:05</photoshop:DateCreated><exif:GPSLatitude>1,30,36S</exif:GPSLatitude><exif:GPSLongitude>2,0E</exif:GPSLongitude>'))
    expect(elements.takenAt).toEqual({ local: '2020-02-03T04:05', tzOffsetMin: null, utc: null })
    expect(elements.location).toEqual({ lat: -1.51, lon: 2, alt: null })
  })

  it('reads the keywords of an XMP file as tags, a list or a single one', () => {
    const dc = 'xmlns:dc="http://purl.org/dc/elements/1.1/"'
    const list = '<dc:subject><rdf:Bag><rdf:li>Beach</rdf:li><rdf:li>R&amp;B &lt;live&gt;</rdf:li><rdf:li>beach</rdf:li></rdf:Bag></dc:subject>'
    expect(parseXmp(xmp(list, dc))).toEqual({ ...NO_FACTS, tags: ['Beach', 'R&B <live>'] })
    expect(parseXmp(xmp('<dc:subject>Beach</dc:subject>', dc)).tags).toEqual(['Beach'])
    // As an export with the names of people has it: a name is not a keyword.
    const people = '<Iptc4xmpExt:PersonInImage xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"><rdf:Bag><rdf:li>Anna</rdf:li></rdf:Bag></Iptc4xmpExt:PersonInImage>'
    expect(parseXmp(xmp(`<dc:subject xmlns:dc="http://purl.org/dc/elements/1.1/"><rdf:Bag><rdf:li>Beach</rdf:li></rdf:Bag></dc:subject>${people}`)).tags).toEqual(['Beach'])
    expect(parseXmp(xmp('<dc:subject><rdf:Bag/></dc:subject><dc:title>Not a tag</dc:title>', dc)).tags).toEqual([])
  })

  it('does not take five stars for a favorite, nor any XML for XMP', () => {
    expect(parseXmp(xmp('', 'xmp:Rating="5"'))).toEqual(NO_FACTS)
    expect(() => parseXmp('<a/>')).toThrow()
    expect(() => parseXmp('not xml')).toThrow()
  })
})

describe('scan', () => {
  const part = (n: number, of: number, exportId?: string) => ({
    [`r-part-0${n}/openphotos-export.json`]: manifestJson(n, of, exportId),
    [`r-part-0${n}/README.txt`]: 'about',
    [`r-part-0${n}/photos/2023-12/IMG_1.jpg`]: `photo ${n}`,
    [`r-part-0${n}/photos/2023-12/IMG_1.jpg.json`]: photoJson(sha(n), { favorite: n === 1 }),
    [`r-part-0${n}/photos/2023-12/IMG_1.jpg.xmp`]: 'not read when there is JSON',
    [`r-part-0${n}/albums/Goa.json`]: albumJson(ALBUM, 'Goa', [{ sha256: sha(n), position: null, addedAt: null, tie: n }], { cover: n === 3 ? sha(3) : null }),
  })

  it('puts the parts of an export together and says which are missing', async () => {
    const found = await look([await zipFile(part(1, 4)), await zipFile(part(3, 4)), await zipFile(part(3, 4))])
    expect(found.photos.map((p) => [p.name, p.sha256, p.facts.favorite])).toEqual([['IMG_1.jpg', sha(1), true], ['IMG_1.jpg', sha(3), false]])
    expect(found.albums).toHaveLength(1)
    expect(found.albums[0]).toMatchObject({ name: 'Goa', cover: sha(3), photos: [{ sha256: sha(1) }, { sha256: sha(3) }] })
    expect(found.missingParts).toEqual([{ parts: 4, missing: [2, 4] }])
    expect(await (await found.photos[1]!.open()).text()).toBe('photo 3')
    expect(found).toMatchObject({ archives: [], ignored: 0, bytes: 14 })
  })

  it('keeps two exports with the same paths apart', async () => {
    const other = { ...part(1, 1, 'e2'), 'r-part-01/photos/2023-12/IMG_1.jpg.json': photoJson(sha(9)) }
    const found = await look([await zipFile(part(1, 1, 'e1')), await zipFile(other)])
    expect(found.photos.map((p) => p.sha256)).toEqual([sha(1), sha(9)])
  })

  it('reads a plain folder with XMP next to the photos, named either way, and skips what systems leave behind', async () => {
    const xmp = (date: string) =>
      `<x xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:DateTimeOriginal="${date}"/></x>`
    const found = await look([
      onDisk('Trip/IMG_1.JPG', 'a', 1_600_000_000_000),
      onDisk('Trip/IMG_1.jpg.xmp', xmp('2001-01-01T00:00:00')),
      onDisk('Trip/raw/IMG_2.NEF', 'b'),
      onDisk('Trip/raw/IMG_2.xmp', xmp('2002-01-01T00:00:00')),
      onDisk('Trip/IMG_3.jpg', 'c'),
      onDisk('Trip/IMG_3.xmp', 'broken'),
      onDisk('Trip/._IMG_1.JPG', 'x'),
      onDisk('__MACOSX/IMG_1.JPG', 'x'),
      onDisk('Trip/.DS_Store', 'x'),
      onDisk('Trip/notes.json', '{"mine": true}'),
      onDisk('Trip/letter.pdf', 'x'),
      onDisk('Trip/IMG_4.jpg', ''),
    ])
    expect(found.photos.map((p) => [p.path, p.modified, p.sha256, p.facts.takenAt?.local])).toEqual([
      ['Trip/IMG_1.JPG', 1_600_000_000_000, null, '2001-01-01T00:00:00'],
      ['Trip/raw/IMG_2.NEF', 1_700_000_000_000, null, '2002-01-01T00:00:00'],
      ['Trip/IMG_3.jpg', 1_700_000_000_000, null, undefined],
    ])
    expect(found.problems).toEqual([{ path: 'Trip/IMG_3.xmp', reason: 'sidecar' }, { path: 'Trip/IMG_4.jpg', reason: 'empty' }])
    expect(found.ignored).toBe(1)
  })

  it('names broken archives and photos it cannot take out, and goes on with the others', async () => {
    const whole = await makeZip(part(1, 1))
    const packedAgain = await zipFile({ 'x/IMG_5.jpg': 'zipped' }, 'again.zip', { deflate: () => true })
    const found = await look([new File([whole.slice(0, 200)], 'half.zip'), new File(['no'], 'page.zip'), packedAgain, await zipFile(part(2, 2))])
    expect(found.archives).toEqual([{ name: 'half.zip', reason: 'incomplete' }, { name: 'page.zip', reason: 'not-zip' }])
    expect(found.problems).toEqual([{ path: 'x/IMG_5.jpg', reason: 'compressed' }])
    expect(found.photos).toHaveLength(1)
  })
})

describe('albumParts', () => {
  const member = (n: number) => ({ sha256: sha(n), position: null, addedAt: null, tie: 0 })
  const album = { id: ALBUM, name: 'Big', createdAt: null, cover: sha(0), photos: Array.from({ length: 2500 }, (_, n) => member(n)) }

  it('sends a large album in several requests and the cover with the last', () => {
    const parts = albumParts(album, (hash) => `asset-${Number(hash)}`)
    expect(parts.map((p) => [p.photos.length, p.cover])).toEqual([[1000, null], [1000, null], [500, 'asset-0']])
    expect(parts[2]!.photos[0]).toEqual({ assetId: 'asset-2000', position: null, addedAt: null, tie: 0 })
  })

  it('makes an empty album too, and leaves out photos that are not there', () => {
    expect(albumParts({ ...album, photos: [] }, () => undefined)).toMatchObject([{ exportedId: ALBUM, cover: null, photos: [] }])
    expect(albumParts(album, (hash) => (hash === sha(7) ? 'a7' : undefined))).toMatchObject([{ cover: null, photos: [{ assetId: 'a7' }] }])
  })
})

describe('ImportRunner', () => {
  const picture = (n: number, over: Partial<ImportPhoto> = {}): ImportPhoto => ({
    path: `r/${n}.jpg`,
    name: `${n}.jpg`,
    mime: 'image/jpeg',
    size: 8,
    modified: 1_700_000_000_000,
    sha256: sha(n),
    facts: NO_FACTS,
    open: async () => new Blob(['12345678']),
    ...over,
  })
  const found = (photos: ImportPhoto[], albums: Scan['albums'] = []): Scan => ({
    photos, albums, bytes: photos.length * 8, missingParts: [], archives: [], problems: [], ignored: 0,
  })
  const favorite = { ...NO_FACTS, favorite: true }

  /** A runner over the real upload engine. The library starts with `have`. */
  function setup(content: Scan, have: number[] = [], over: { [K in keyof ImportApi]?: Mock<ImportApi[K]> } = {}) {
    const library = new Map(have.map((n) => [sha(n), `asset-${n}`]))
    const transport = new FakeTransport()
    transport.completeBehavior = (id) => {
      const name = transport.created[Number(id.slice(1)) - 1]!.fileName
      const n = Number.parseInt(name, 10)
      library.set(sha(n), `asset-${n}`)
      return { state: 'complete', assetId: `asset-${n}`, duplicate: false }
    }
    const engine = new UploadEngine({
      transport,
      hasher: new FakeHasher(),
      store: new MemoryQueueStore(),
      online: true,
      options: { checkBatchMs: 0, retry: { attempts: 0 } },
    })
    const api = {
      known: vi.fn<ImportApi['known']>(async (hashes) => Object.fromEntries(hashes.flatMap((h) => (library.has(h) ? [[h, library.get(h)!]] : [])))),
      photos: vi.fn<ImportApi['photos']>(async () => {}),
      album: vi.fn<ImportApi['album']>(async () => {}),
      ...over,
    }
    const runner = new ImportRunner({ engine, api, retryMs: [1, 1], online: () => true, read: async () => content })
    const finished = () => {
      const state = runner.getSnapshot()
      if (state.phase !== 'finished') throw new Error(state.phase)
      return state
    }
    return { runner, transport, engine, api, library, finished, choose: () => runner.choose([new File(['x'], 'x.zip')]) }
  }

  it('uploads only what the library does not have, then puts back details and albums', async () => {
    const album = { id: ALBUM, name: 'Goa', createdAt: null, cover: sha(2), photos: [2, 1].map((n) => ({ sha256: sha(n), position: String(n), addedAt: null, tie: 0 })) }
    const s = setup(found([picture(1, { facts: favorite }), picture(2, { facts: favorite }), picture(3)], [album]), [1])
    await s.choose()
    expect(s.runner.getSnapshot().phase).toBe('ready')
    expect(s.transport.created).toHaveLength(0)

    const phases: string[] = []
    s.runner.subscribe(() => {
      const state: ImportState = s.runner.getSnapshot()
      const now = state.phase === 'running' ? state.step : state.phase
      if (phases.at(-1) !== now) phases.push(now)
    })
    const running = s.runner.start()
    expect(transferActivity.get()).toBe(true)
    await running
    expect(transferActivity.get()).toBe(false)
    expect(phases).toEqual(['checking', 'uploading', 'albums', 'finished'])
    expect(s.transport.created.map((c) => c.fileName)).toEqual(['2.jpg', '3.jpg'])
    expect(s.transport.created[0]).toMatchObject({ lastModified: 1_700_000_000_000, mime: 'image/jpeg' })
    // A photo with nothing to put back is not sent.
    expect(s.api.photos.mock.calls.map(([photos]) => photos)).toEqual([
      [{ assetId: 'asset-1', favorite: true }],
      [{ assetId: 'asset-2', favorite: true }],
    ])
    expect(s.api.album.mock.calls.map(([a]) => a)).toMatchObject([{ exportedId: ALBUM, cover: 'asset-2', photos: [{ assetId: 'asset-2' }, { assetId: 'asset-1' }] }])
    expect(s.finished()).toMatchObject({ stopped: false, counts: { uploaded: 2, already: 1, bytes: 24, failed: [], different: [], albums: 1, withoutFacts: 0 } })
  })

  it('says what failed, and trying again does only that', async () => {
    const s = setup(found([picture(1), picture(2), picture(3, { open: async () => Promise.reject(new Error('gone')) })]))
    s.transport.partBehavior = (id) => (id === 's2' ? new TransportError('http', { status: 413, code: 'file_too_large' }) : undefined)
    await s.choose()
    await s.runner.start()
    expect(s.finished().counts).toMatchObject({ uploaded: 1, failed: expect.arrayContaining([{ path: 'r/2.jpg', code: 'too-large' }, { path: 'r/3.jpg', code: 'unreadable' }]) })
    s.transport.partBehavior = () => undefined
    await s.runner.start()
    expect(s.transport.created.map((c) => c.fileName)).toEqual(['1.jpg', '2.jpg', '2.jpg'])
    expect(s.finished().counts).toMatchObject({ uploaded: 1, already: 1, failed: [{ path: 'r/3.jpg' }] })
  })

  it('stops, takes its files out of the upload list, and goes on later without sending anything twice', async () => {
    const s = setup(found([1, 2, 3, 4, 5].map((n) => picture(n))))
    let sent = 0
    const complete = s.transport.completeBehavior
    s.transport.completeBehavior = (id, call) => {
      if (++sent === 2) s.runner.stop()
      return complete(id, call)
    }
    await s.choose()
    await s.runner.start()
    expect(s.finished().stopped).toBe(true)
    expect(s.api.album).not.toHaveBeenCalled()
    expect(s.engine.getSnapshot().items.every((i) => i.state === 'done')).toBe(true)
    const before = s.library.size
    expect(before).toBeLessThan(5)

    s.transport.completeBehavior = complete
    const created = s.transport.created.length
    await s.runner.start()
    expect(s.library.size).toBe(5)
    expect(s.transport.created.length - created).toBe(5 - before)
    expect(s.finished()).toMatchObject({ stopped: false, counts: { failed: [] } })
  })

  it('waits out a server that is away, and one refused photo does not hold up the others', async () => {
    let away = 2
    const photos = vi.fn<ImportApi['photos']>(async (batch) => {
      if (away-- > 0) throw new ApiError({ status: 503 })
      if (batch.some((p) => p.assetId === 'asset-2')) throw new ApiError({ status: 422 })
    })
    const s = setup(found([1, 2, 3, 4].map((n) => picture(n, { facts: favorite }))), [1, 2, 3, 4], { photos })
    await s.choose()
    await s.runner.start()
    const accepted = photos.mock.calls.map(([batch]) => batch.map((p) => p.assetId)).filter((ids) => !ids.includes('asset-2'))
    expect(accepted.flat().sort()).toEqual(['asset-1', 'asset-3', 'asset-4'])
    expect(s.finished().counts).toMatchObject({ already: 4, withoutFacts: 1 })
  })

  it('tells of an album that could not be made', async () => {
    const album = vi.fn<ImportApi['album']>(async () => Promise.reject(new ApiError({ status: 409 })))
    const s = setup(found([], [{ id: ALBUM, name: 'Goa', createdAt: null, cover: null, photos: [] }]), [], { album })
    await s.choose()
    await s.runner.start()
    expect(album).toHaveBeenCalledTimes(1)
    expect(s.finished().counts).toMatchObject({ albums: 0, albumsFailed: ['Goa'] })
  })

  it('notices a photo that is not what its sidecar says, and still puts it into its album', async () => {
    const album = { id: ALBUM, name: 'Goa', createdAt: null, cover: null, photos: [{ sha256: sha(77), position: null, addedAt: null, tie: 0 }] }
    // The sidecar of 1.jpg names another content than the one that arrives.
    const s = setup(found([picture(1, { sha256: sha(77) })], [album]))
    await s.choose()
    await s.runner.start()
    expect(s.finished().counts).toMatchObject({ uploaded: 1, different: ['r/1.jpg'] })
    expect(s.api.album.mock.calls.map(([a]) => a)).toMatchObject([{ photos: [{ assetId: 'asset-1' }] }])
  })

  it('counts a file the user took out of the upload list as not imported', async () => {
    const s = setup(found([picture(1)]))
    s.transport.hold = true
    await s.choose()
    const running = s.runner.start()
    await vi.waitFor(() => expect(s.transport.held).toHaveLength(1))
    s.engine.cancelAll()
    await running
    expect(s.finished()).toMatchObject({ stopped: false, counts: { failed: [{ path: 'r/1.jpg', code: 'cancelled' }] } })
  })
})
