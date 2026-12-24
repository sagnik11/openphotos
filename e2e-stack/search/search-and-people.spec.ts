import { randomBytes } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test'
import {
  count,
  draw,
  facesIn,
  facesOf,
  firstRun,
  get,
  inBucket,
  jobs,
  listAssets,
  measured,
  ml,
  ORIGIN,
  overlap,
  pathOf,
  peak,
  people,
  pictures,
  search,
  send,
  spread,
  sql,
  state,
  status,
  stem,
  stopWatching,
  tool,
  watchMemory,
  WRITES,
  type Feature,
  type Person,
  type Place,
  type Row,
} from './kit'

// Smart search and people as one story on the real stack: the worker fetches the real models, looks at real pictures
// (pictures.json), and the app is used in a browser by the owner and by a partner. Every step needs the one before it.
// docs/design/search-and-people.md is the contract; what it promises and what the other tests cannot show is checked here:
// that the client and the server mean the same, that the models find the right pictures, and that nobody sees too much.

test.describe.configure({ mode: 'serial' })

/** Off until the server can group faces: E2E_PEOPLE=on in .github/workflows/e2e-search.yml. */
const PEOPLE = process.env.E2E_PEOPLE === 'on'

const password = () => randomBytes(18).toString('base64url')
const owner = { email: 'owner@example.com', name: 'Olivia Owner', password: password() }
const partner = { email: 'partner@example.com', name: 'Paul Partner', password: password() }
/** The name the owner gives somebody. Nobody else may ever be sent it. */
const SECRET_NAME = 'Zebulon Quarterstaff'

const CAT = 'IMG_0101.png'
const COFFEE = 'IMG_0102.png'
const ROCKET = 'IMG_0103.jpg'
const BEACH = 'IMG_0106.jpg'
const TREE = 'IMG_0204.jpg'
/** Drawn from the others: a part of the cat, two people at known places, and one of them lying down. */
const CROP = 'IMG_0150.jpg'
const DUO = 'IMG_0151.jpg'
const TURNED = 'IMG_0152.jpg'
const CLIP = 'clip.mp4'
const LEFT: Place = { x: 0.05, y: 0.45, w: 0.4, h: 0.4 }
const RIGHT: Place = { x: 0.52, y: 0.05, w: 0.45, h: 0.45 }

const modelFiles = JSON.parse(readFileSync(join(import.meta.dirname, '../../server/src/openphotos/ml/manifest.json'), 'utf8')) as {
  search: { files: Record<string, { sha256: string }> }
}

/** What somebody types, and the pictures that are right in the first place. No file has these words in its name. */
const TEXTS: Array<[text: string, right: string[]]> = [
  ['a cat', [CAT, CROP]],
  ['cup of coffee', [COFFEE]],
  ['rocket launch', [ROCKET]],
  ['dog', ['IMG_0104.jpg', 'IMG_0105.jpg']],
  ['beach at sunrise', [BEACH]],
  ['musicians in the street', ['IMG_0107.jpg']],
  ['astronaut in a white spacesuit', ['IMG_0302.jpg', 'IMG_0304.jpg', 'IMG_0403.jpg']],
]
/** NASA does not say what is worn here, so its place among the spacesuits is no mistake. */
const UNSAID = 'IMG_0402.jpg'
/** A tree in the background of TREE, by NASA's description. Two words have to do. */
const SHORT = ['christmas tree', 'a photo of a christmas tree', 'a man next to a christmas tree']

type Session = { context: BrowserContext; page: Page }
let own: Session
let theirs: Session
/** Ids by file name, in the library of each. */
let mine = new Map<string, string>()
let partners = new Map<string, string>()
/** The library of the owner as it stands, by file name. */
const uploaded = [...pictures.filter((p) => p.library === 'owner' || p.library === 'both').map((p) => p.name), CROP, DUO, TURNED, CLIP]
const partnersUploads = pictures.filter((p) => p.library === 'partner' || p.library === 'both').map((p) => p.name)
const foreign: string[] = []
/** Everything the server sent to the partner's browser, for a last look. */
const saidToPartner: string[] = []

const nameOf = (id: string, among = mine) => [...among].find(([, one]) => one === id)?.[0] ?? id
const file = (name: string) => (name === CLIP ? state.clip : pathOf(name))
const byName = (rows: Row[]) => new Map(rows.map((r) => [r.fileName, r.id]))

const box = (page: Page) => page.getByRole('textbox', { name: 'Search photos' })
const tiles = (page: Page) => page.locator('.photo-card')
const shown = (page: Page) => page.getByRole('grid').getAttribute('data-count').then(Number)
const account = (page: Page) => page.getByRole('region', { name: 'Smart search and people' })
const notice = (page: Page) => page.getByRole('region', { name: /what is in your photos|People in your photos/ })
const card = (page: Page, person: string) => page.locator(`li[data-person="${person}"]`)

async function open(browser: Browser): Promise<Session> {
  const context = await browser.newContext({ baseURL: state.baseURL, ignoreHTTPSErrors: true, viewport: { width: 1280, height: 900 } })
  await context.tracing.start({ screenshots: true, snapshots: true })
  context.on('request', (request) => {
    const url = new URL(request.url())
    if (/^https?:$/.test(url.protocol) && url.origin !== ORIGIN) foreign.push(url.href)
  })
  return { context, page: await context.newPage() }
}

/** Looks for the text in the box, as a user does, until the server is ready; the grid must show what it answered, in that order. */
async function look(page: Page, text: string) {
  const answered = page.waitForResponse(
    async (r) => new URL(r.url()).pathname === '/api/search' && r.ok() && r.request().postDataJSON().text === text && ((await r.json()) as { ready: boolean }).ready,
    { timeout: 60_000 },
  )
  await box(page).fill(text)
  await box(page).press('Enter')
  const answer = (await (await answered).json()) as Awaited<ReturnType<typeof search>>['answer']
  const names = answer.items.map((i) => i.asset.fileName)
  if (names.length > 0) {
    await expect.poll(() => shown(page), `photos on the page for “${text}”`).toBe(names.length)
    await expect(tiles(page).first(), `the first photo for “${text}”`).toHaveAccessibleName(new RegExp(stem(names[0]!)))
  }
  return names
}

/** Waits until nothing is left to look at, whatever the page shows meanwhile. */
async function looked(page: Page, total: number, feature: 'search' | 'people' = 'search', timeout = 6 * 60_000) {
  await expect
    .poll(async () => (({ state, done, total, failed }: Feature) => ({ state, done, total, failed }))((await ml(page))[feature]), { timeout, intervals: [1_000] })
    .toEqual({ state: 'idle', done: total, total, failed: 0 })
}

test.beforeAll(async ({ browser }) => {
  for (const { name } of pictures) if (!existsSync(pathOf(name))) throw new Error(`${name} is missing: python3 e2e-stack/search/fetch_pictures.py`)
  await draw(browser, CROP, { width: 900, height: 600 }, [{ from: CAT, at: { x: 0, y: 0, w: 1, h: 1 }, cut: { x: 1 / 6, y: 1 / 6, w: 2 / 3, h: 2 / 3 } }])
  own = await open(browser)
  theirs = await open(browser)
  theirs.context.on('response', (response) => {
    if (!new URL(response.url()).pathname.startsWith('/api/') || !(response.headers()['content-type'] ?? '').includes('json')) return
    response.text().then((text) => saidToPartner.push(`${response.url()} ${text}`), () => {})
  })
  watchMemory()
})

// Playwright needs the destructuring pattern, even an empty one.
// oxlint-disable-next-line no-empty-pattern
test.afterEach(async ({}, info) => {
  if (info.status !== info.expectedStatus) {
    for (const [name, session] of [['owner', own], ['partner', theirs]] as const) {
      await info.attach(`${name}-page`, { body: await session.page.screenshot().catch(() => Buffer.alloc(0)), contentType: 'image/png' })
    }
    console.log('jobs:', JSON.stringify(sql('SELECT stage, status, error, count(*) AS n FROM jobs GROUP BY 1, 2, 3 ORDER BY 1, 2')))
    console.log('progress:', JSON.stringify(sql('SELECT * FROM ml_progress')))
  }
  expect.soft(foreign, 'no request may leave the stack').toEqual([])
})

test.afterAll(async () => {
  stopWatching()
  for (const [name, session] of [['owner', own], ['partner', theirs]] as const) {
    await session?.context.tracing.stop({ path: join(import.meta.dirname, '..', 'test-results', `trace-${name}.zip`) }).catch(() => {})
    await session?.context.close().catch(() => {})
  }
})

// --- the owner ------------------------------------------------------------------------------------------------

test('a new server has both features on, and says so once', async ({ browser }) => {
  const { page } = own
  await firstRun(page, owner)
  const now = await ml(page)
  expect(now.search).toMatchObject({ available: true, on: true, done: 0, total: 0 })
  expect(now.people.available, 'E2E_PEOPLE says whether this server can do people').toBe(PEOPLE)
  if (PEOPLE) expect(now.people).toMatchObject({ on: true, onForMe: true })
  expect(now.notice).toEqual({ version: 1, answered: false })

  // Two people at known places of a picture, and one of them on a picture that is stored lying down.
  await draw(browser, DUO, { width: 2400, height: 1500 }, [
    { from: 'IMG_0201.jpg', at: LEFT },
    { from: 'IMG_0401.jpg', at: RIGHT },
  ])
  await draw(browser, TURNED, { width: 1600, height: 1000 }, [{ from: 'IMG_0301.jpg', at: { x: 0, y: 0, w: 1, h: 1 } }], true)

  await page.goto('/')
  await expect(notice(page)).toBeVisible()
  await expect(notice(page)).toContainText('no photo is sent to anybody')
  await expect(notice(page)).toContainText(PEOPLE ? 'You can do the same with search, for the whole server.' : 'at any time in Account')
  await notice(page)
    .getByRole('button', { name: PEOPLE ? 'OK, keep both' : 'OK' })
    .click()
  await expect(notice(page)).toHaveCount(0)
  await expect.poll(async () => (await ml(page)).notice.answered).toBe(true)
  await page.reload()
  await expect(box(page)).toHaveAttribute('placeholder', /dog on a beach/)
  await expect(notice(page)).toHaveCount(0)
})

/** How long the owner waits for the first picture of Photos, with nothing in the browser's cache. */
async function firstLoad(browser: Browser): Promise<number> {
  const context = await browser.newContext({ baseURL: state.baseURL, ignoreHTTPSErrors: true, viewport: { width: 1280, height: 900 }, storageState: await own.context.storageState() })
  try {
    const page = await context.newPage()
    const started = Date.now()
    await page.goto('/')
    await page.waitForFunction(() => [...document.querySelectorAll<HTMLImageElement>('.photo-card img')].some((i) => i.complete && i.naturalWidth > 0), undefined, { timeout: 60_000 })
    return Date.now() - started
  } finally {
    await context.close()
  }
}

test('the owner uploads, and sees how far the server is until it is done', async ({ browser }) => {
  test.setTimeout(10 * 60_000)
  const { page } = own
  const started = Date.now()
  await page.locator('input[type=file]').first().setInputFiles(uploaded.map(file))
  await expect(page.getByText(/^Uploads finished/).first()).toBeVisible({ timeout: 2 * 60_000 })
  await expect(page.getByText('Uploads finished with errors')).toHaveCount(0)

  // Every photo counts from the start, also those that wait for their preview: nothing is up to date yet.
  const begun = (await ml(page)).search
  expect(begun.total).toBe(uploaded.length)
  expect(begun.state).not.toBe('idle')
  // Account, right away and without loading the page anew: what it says has to move by itself.
  await page.getByRole('link', { name: 'Account' }).first().click()
  const line = account(page).locator('.ml-status p').first()
  const lines: string[] = []
  /** While the server works: every answer of `GET /api/ml`, in ms, and one load of Photos. */
  const answers: number[] = []
  let busyLoad: Promise<number> | undefined
  await expect
    .poll(
      async () => {
        const text = (await line.textContent({ timeout: 1_000 }).catch(() => null))?.trim()
        if (text && text !== lines.at(-1)) lines.push(text)
        const asked = Date.now()
        const { search } = await ml(page)
        if (search.state === 'indexing') {
          answers.push(Date.now() - asked)
          busyLoad ??= firstLoad(browser)
        }
        return [search.state, search.done, search.failed]
      },
      { timeout: 6 * 60_000, intervals: [400] },
    )
    .toEqual(['idle', uploaded.length, 0])
  measured(`${uploaded.length} files uploaded, processed and looked at for the search in ${Math.round((Date.now() - started) / 1000)} s, with fetching the models`)
  console.log('the Account page said:', lines)
  expect.soft(lines.some((l) => /Getting ready|Looking at your photos/.test(l)), 'it said that it was working').toBe(true)
  await expect(line, 'and that it is done').toHaveText(new RegExp(`Up to date.*${uploaded.length} of ${uploaded.length} photos`), { timeout: 30_000 })

  // Looking at photos may not hold up the app. The bounds are wide, for a slow machine: what they would catch is a wait
  // for a photo that is being looked at, or for a model.
  expect(busyLoad, 'Photos was opened while the server looked at photos').toBeDefined()
  const busy = await busyLoad!
  if (PEOPLE) await looked(page, uploaded.length, 'people')
  const quiet = await firstLoad(browser)
  measured(`the first picture of Photos, nothing cached: ${busy} ms while the server looks at photos, ${quiet} ms when it is done`)
  measured(`GET /api/ml while the server looks at photos: ${spread(answers)}`)
  expect.soft(busy, 'Photos while the server looks at photos').toBeLessThan(5_000)
  expect.soft(Math.max(...answers), 'GET /api/ml while the server looks at photos').toBeLessThan(1_000)

  mine = byName(await listAssets(page))
  expect([...mine.keys()].sort()).toEqual([...uploaded].sort())
  // One vector for a photo, three for a video.
  const parts = sql<{ name: string; n: number }>('SELECT a.file_name AS name, count(v.asset_id) AS n FROM assets a LEFT JOIN asset_vectors v ON v.asset_id = a.id GROUP BY 1')
  expect(Object.fromEntries(parts.map((p) => [p.name, p.n]))).toEqual(Object.fromEntries(uploaded.map((name) => [name, name === CLIP ? 3 : 1])))
  // The worker put the pinned model files into the bucket, where the api gets its part.
  const models = Object.values(modelFiles.search.files).map((f) => `models/${f.sha256}`)
  expect(inBucket(models)).toEqual(models)
})

test('search by description: the right picture comes first', async () => {
  const { page } = own
  const started = Date.now()
  const first = await search(page, { text: 'a tall building' })
  expect(first.status, first.text).toBe(200)
  measured(`the very first search on this server: ${first.ms} ms, ready ${first.answer.ready}`)

  await page.getByRole('link', { name: 'Photos' }).first().click()
  for (const [text, right] of TEXTS.slice(0, 4)) {
    const names = await look(page, text)
    expect.soft(right, `first for “${text}” in the app, of ${names.join(', ')}`).toContain(names[0])
  }
  const times: number[] = []
  for (const [text, right] of TEXTS) {
    const { answer, ms } = await search(page, { text })
    times.push(ms)
    console.log(`“${text}”: ${answer.items.map((i) => `${i.asset.fileName} ${i.match}`).join(', ') || 'nothing'}`)
    expect.soft(answer.items[0]?.match, `“${text}” is no file name`).not.toBe('name')
    const best = answer.items.map((i) => i.asset.fileName).find((name) => name !== UNSAID)
    expect.soft(right, `first for “${text}”`).toContain(best)
    expect(answer).toMatchObject({ ready: true, indexed: uploaded.length, total: uploaded.length })
  }
  measured(`a search with everything in memory: ${spread(times)}`)
  for (const text of SHORT) {
    const { answer } = await search(page, { text })
    console.log(`“${text}”: ${answer.items.map((i) => `${i.asset.fileName} ${i.match}`).join(', ') || 'nothing'}`)
    expect.soft(answer.items[0]?.asset.fileName, `first for “${text}”`).toBe(TREE)
  }
  // A dog comes first and is a strong match. That a cat may come before the second dog, among the weaker ones, is a known
  // limit of the model (README.md).
  const dogs = (await search(page, { text: 'dog' })).answer.items.map((i) => ({ name: i.asset.fileName, match: i.match }))
  const said = `“dog” found ${dogs.map((d) => `${d.name} ${d.match}`).join(', ')}`
  const isDog = (name: string) => ['IMG_0104.jpg', 'IMG_0105.jpg'].includes(name)
  expect.soft(dogs[0]?.match, said).toBe('strong')
  expect.soft(isDog(dogs[0]?.name ?? ''), said).toBe(true)
  expect.soft(dogs.filter((d) => isDog(d.name)).length, said).toBe(2)
  expect.soft(dogs.filter((d) => [CAT, CROP].includes(d.name) && d.match === 'strong'), said).toEqual([])
  for (const text of ['birthday cake', 'swimming pool', 'football match']) {
    const { answer } = await search(page, { text })
    expect.soft(answer.items.filter((i) => i.match !== 'weak'), `nothing here shows “${text}”`).toEqual([])
  }
  measured(`memory of the api with the model for texts loaded: at most ${peak('api', started).mib} MiB`)

  // The filters go on working. A name is still found, before anything else.
  await send(page, 'put', `/assets/${mine.get(CROP)}/favorite`)
  await page.goto('/favorites?q=a%20cat')
  await expect.poll(() => shown(page)).toBe(1)
  await expect(tiles(page).first()).toHaveAccessibleName(new RegExp(stem(CROP)))
  const named = await search(page, { text: stem(COFFEE) })
  expect(named.answer.items[0]).toMatchObject({ match: 'name', asset: { fileName: COFFEE } })
})

test('“More like this” shows the same cat first', async () => {
  const { page } = own
  await page.goto('/')
  await look(page, 'a cat')
  await page.getByRole('button', { name: new RegExp(`^Open ${stem(CAT)}(,|$)`) }).click()
  const viewer = page.getByRole('dialog').first()
  await viewer.getByRole('button', { name: 'More like this' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: 'More like this' })).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`like=${mine.get(CAT)}`))
  await expect(tiles(page).first()).toHaveAccessibleName(new RegExp(stem(CROP)))
  await expect(page.getByText(`Photos that look like ${stem(CAT)}`)).toBeVisible()
  const { answer } = await search(page, { similarTo: mine.get(CAT)! })
  console.log('like the cat:', answer.items.map((i) => `${i.asset.fileName} ${i.match}`))
  expect(answer.items.map((i) => i.asset.id)).not.toContain(mine.get(CAT))
  expect(answer.items[0]).toMatchObject({ match: 'strong', asset: { fileName: CROP } })
})

// --- people, the owner --------------------------------------------------------------------------------------------

/** The only person in the picture, where it is known who that is. */
const whose = new Map([...pictures.filter((p) => p.who.length === 1).map((p) => [p.name, p.who[0]!] as const), [TURNED, 'meir'] as const])

/** How well the faces are told apart: collected here and held against the thresholds at the very end, so that what the app does with groups is tried all the same. */
const untuned: string[] = []
const tuned = (fine: boolean, what: string) => {
  if (fine) return
  untuned.push(what)
  console.log(`THRESHOLDS ${what}`)
}

/** Waits until the faces of all photos are found and grouped: that comes 45 s after the last photo. */
async function grouped(page: Page, total: number) {
  await looked(page, total, 'people')
  await expect
    .poll(() => sql("SELECT status, error, count(*) AS n FROM jobs WHERE stage = 'people-group' GROUP BY 1, 2").map((j) => (j as { status: string }).status), { timeout: 3 * 60_000, intervals: [2_000] })
    .toEqual(['succeeded'])
}

/** Every face, for the log: where, how good, and in whose group. */
function printFaces(library: Map<string, string>, found: Array<{ person: Person; who: Set<string> }>) {
  const rows = sql<{ name: string; id: string; person: string | null; quality: number; box: number[]; by: string | null }>(
    'SELECT a.file_name AS name, a.id, f.person_id AS person, f.quality, f.box, f.assigned_by AS by FROM faces f JOIN assets a ON a.id = f.asset_id ORDER BY 1, f.quality DESC',
  ).filter((row) => [...library.values()].includes(row.id))
  for (const row of rows) {
    const group = found.find((g) => g.person.id === row.person)
    const where = row.person === null ? 'nobody' : group ? `group of ${[...group.who].join(' and ') || 'unknown'}` : 'a small group'
    console.log(`face in ${row.name}: quality ${Number(row.quality).toFixed(2)}, box ${row.box.map((n) => Number(n).toFixed(2)).join(' ')}, ${where}`)
  }
}

/** For each group: the people it is known to hold. More than one is a mix. */
async function groups(page: Page, ids = mine) {
  const out: Array<{ person: Person; who: Set<string>; photos: string[] }> = []
  for (const person of await people(page)) {
    const photos = (await facesOf(page, person.id)).map((f) => nameOf(f.assetId, ids))
    out.push({ person, photos, who: new Set(photos.flatMap((name) => whose.get(name) ?? [])) })
  }
  return out
}

async function groupOf(page: Page, who: string, ids = mine) {
  const found = (await groups(page, ids)).filter((g) => g.who.has(who))
  expect(found.length, `a group of ${who}`).toBeGreaterThan(0)
  return found.sort((a, b) => b.photos.length - a.photos.length)[0]!
}

test('People: groups that hold one person each, and a name for one of them', async () => {
  test.skip(!PEOPLE)
  test.setTimeout(8 * 60_000)
  const { page } = own
  await grouped(page, uploaded.length)
  const found = await groups(page)
  printFaces(mine, found)
  for (const { person, who, photos } of found) console.log(`group of ${person.count}: ${[...who].join(' and ') || 'unknown'}: ${photos.join(', ')}`)
  for (const { who, photos } of found) tuned(who.size <= 1, `${[...who].join(' and ')} are in one group: ${photos.join(', ')}`)
  for (const person of ['glover', 'meir', 'koch']) {
    const theirs = found.filter((g) => g.who.has(person))
    tuned(theirs.length === 1, `${person} has ${theirs.length} groups`)
    const missing = [...whose].filter(([name, who]) => who === person && mine.has(name) && !theirs.some((g) => g.photos.includes(name))).map(([name]) => name)
    tuned(missing.length === 0, `${person} is not in a group with ${missing.join(', ')}`)
  }

  await page.goto('/')
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'People' }).click()
  await expect(page.locator('.person-card')).toHaveCount(found.length)
  await expect.poll(() => page.locator('.person-card img').evaluateAll((all) => all.filter((i) => (i as HTMLImageElement).naturalWidth > 0).length), 'face pictures').toBe(found.length)

  const glover = found.find((g) => g.who.has('glover'))!
  await card(page, glover.person.id).getByRole('button', { name: 'Add name' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Name').fill(SECRET_NAME)
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(page.locator('.person-card').first(), 'named people come first').toHaveAccessibleName(new RegExp(`^${SECRET_NAME}`))
  await page.reload()
  await expect(page.locator('.person-card').first()).toHaveAccessibleName(new RegExp(`^${SECRET_NAME}`))

  // The same name again is refused with who has it, and the app offers to merge.
  const meir = found.find((g) => g.who.has('meir'))!
  const taken = await page.request.patch(`/api/people/${meir.person.id}`, { headers: WRITES, data: { name: SECRET_NAME.toLowerCase() } })
  expect(taken.status()).toBe(409)
  expect(await taken.json()).toMatchObject({ detail: { code: 'name_taken', personId: glover.person.id } })

  // The filter shows the photos of the group, and the search works inside it.
  await page.goto('/')
  await page.getByRole('button', { name: /^People/ }).click()
  await page.getByRole('checkbox', { name: new RegExp(`^${SECRET_NAME}`) }).check()
  await expect.poll(() => shown(page)).toBe(new Set(glover.photos).size)
  await page.keyboard.press('Escape')
  const inside = (await search(page, { text: 'astronaut', filter: { personIds: [glover.person.id] } })).answer.items.map((i) => i.asset.fileName)
  expect(inside.length).toBeGreaterThan(0)
  expect(inside.filter((name) => !glover.photos.includes(name)), 'only photos of the person').toEqual([])
})

test('People: merged by mistake, and undone', async () => {
  test.skip(!PEOPLE)
  const { page } = own
  const all = async () => Object.fromEntries((await groups(page)).map((g) => [g.person.id, [g.person.name, [...g.photos].sort()]]))
  const before = await all()
  const [a, b] = [await groupOf(page, 'glover'), await groupOf(page, 'meir')]
  await page.goto('/people')
  await page.getByRole('button', { name: 'Select' }).click()
  await card(page, a.person.id).getByRole('checkbox').check()
  await card(page, b.person.id).getByRole('checkbox').check()
  await page.getByRole('toolbar', { name: 'Selected people' }).getByRole('button', { name: 'Merge' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('radio', { name: new RegExp(`^${SECRET_NAME}`) }), 'the name stays').toBeChecked()
  await dialog.getByRole('button', { name: 'Merge' }).click()
  await expect(page.getByText(`Merged into ${SECRET_NAME}.`)).toBeVisible()
  await expect(page.locator('.person-card')).toHaveCount(Object.keys(before).length - 1)
  expect((await people(page)).find((p) => p.id === a.person.id)!.count).toBe(new Set([...a.photos, ...b.photos]).size)
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(page.getByText('They are apart again.')).toBeVisible()
  expect(await all()).toEqual(before)
})

test('People: “not this person” stays so', async () => {
  test.skip(!PEOPLE)
  test.setTimeout(5 * 60_000)
  const { page } = own
  const koch = await groupOf(page, 'koch')
  const [face] = await facesOf(page, koch.person.id)
  await page.goto(`/people/${koch.person.id}/faces`)
  await page.getByRole('checkbox', { name: 'Face 1', exact: true }).check()
  await page.getByRole('button', { name: 'Not this person' }).click()
  await expect(page.getByText('1 face taken out.')).toBeVisible()
  await expect.poll(async () => (await facesOf(page, koch.person.id)).map((f) => f.id)).not.toContain(face!.id)
  expect(sql('SELECT face_id, person_id FROM face_not_person')).toEqual([{ face_id: face!.id, person_id: koch.person.id }])
  expect((await facesIn(page, face!.assetId)).find((f) => f.id === face!.id)?.person ?? null).toBeNull()
  // A correction has the faces grouped again: others may come to the person, this one may not come back.
  await grouped(page, uploaded.length)
  const after = await facesOf(page, koch.person.id)
  console.log(`${nameOf(face!.assetId)} taken out; the person had ${koch.photos.join(', ')} and has ${after.map((f) => nameOf(f.assetId)).join(', ')}`)
  expect(after.map((f) => f.id)).not.toContain(face!.id)
})

test('People: the boxes lie on the faces', async () => {
  test.skip(!PEOPLE)
  const { page } = own
  const single = async (name: string) => {
    const found = await facesIn(page, mine.get(name)!)
    return found.sort((a, b) => b.box[2] * b.box[3] - a.box[2] * a.box[3])[0]!.box
  }
  const onto = ([x, y, w, h]: readonly number[], at: Place) => [at.x + x! * at.w, at.y + y! * at.h, w! * at.w, h! * at.h]
  // The same two faces where they were put on the large picture.
  const expected = [onto(await single('IMG_0201.jpg'), LEFT), onto(await single('IMG_0401.jpg'), RIGHT)]
  // Stored lying down: the box is for the picture as it is seen.
  expect.soft(overlap(await single(TURNED), await single('IMG_0301.jpg')), 'the box on a picture stored lying down').toBeGreaterThan(0.6)

  await page.goto(`/?open=${mine.get(DUO)}`)
  await expect(page.getByRole('dialog').first()).toBeVisible()
  const info = page.getByRole('button', { name: /info/i }).first()
  if ((await info.getAttribute('aria-pressed')) !== 'true') await info.click()
  const row = page.getByRole('region', { name: 'People' })
  await expect(row.getByRole('link', { name: SECRET_NAME })).toBeVisible()
  await row.getByRole('button', { name: 'Show faces' }).click()
  await expect(page.locator('.face-box')).toHaveCount(2)
  const drawn = () =>
    page.evaluate(() => {
      const picture = document.querySelector('.zoom-stage img, .lightbox-stage img')!.getBoundingClientRect()
      return [...document.querySelectorAll('.face-box')]
        .map((el) => el.getBoundingClientRect())
        .map((b) => [(b.x - picture.x) / picture.width, (b.y - picture.y) / picture.height, b.width / picture.width, b.height / picture.height])
        .sort((a, b) => a[0]! - b[0]!)
    })
  await expect.poll(async () => (await drawn()).map((b, i) => overlap(b, expected[i]!) > 0.6), `the boxes on the page, ${JSON.stringify(expected)}`).toEqual([true, true])
  console.log('boxes on the page:', JSON.stringify(await drawn()), 'faces put at:', JSON.stringify(expected))
})

// --- the partner ------------------------------------------------------------------------------------------------------

const SHARED = [ROCKET, BEACH, 'IMG_0201.jpg']
let album = ''
let share = ''

test('the partner finds what is shared, and nothing else of the owner', async () => {
  test.setTimeout(8 * 60_000)
  const { page } = own
  await page.goto('/admin/users')
  await page.getByRole('button', { name: 'Create invite link' }).click()
  const link = await page.locator('.created-link input').inputValue()
  const their = theirs.page
  await their.goto(link)
  await their.locator('#invite-email').fill(partner.email)
  await their.locator('#invite-name').fill(partner.name)
  await their.locator('#invite-password').fill(partner.password)
  await their.locator('#invite-confirm').fill(partner.password)
  await their.locator('#invite-ack').check()
  await their.getByRole('button', { name: 'Create my account' }).click()
  await expect(their).toHaveURL(`${ORIGIN}/`)

  // Everybody is told, with what is theirs to decide. What the server's owner decides is not said.
  await expect(notice(their)).toContainText('The owner of this server')
  await notice(their).getByRole('button', { name: /^OK/ }).click()
  expect((await ml(their)).search).toMatchObject({ available: true, on: null, total: 0 })

  await their.locator('input[type=file]').first().setInputFiles(partnersUploads.map(file))
  await expect(their.getByText(/^Uploads finished/).first()).toBeVisible({ timeout: 60_000 })
  await looked(their, partnersUploads.length)
  partners = byName(await listAssets(their))
  expect([...partners.keys()].sort()).toEqual([...partnersUploads].sort())

  album = (await send<{ id: string }>(page, 'post', '/albums', { name: 'For Paul', assetIds: SHARED.map((name) => mine.get(name)) })).id
  const made = await send<{ status: string; share: { id: string } }>(page, 'post', `/albums/${album}/shares`, { email: partner.email, role: 'viewer' })
  expect(made.status).toBe('shared')
  share = made.share.id

  // In the album, in the app.
  await their.goto(`/shared/${album}`)
  await expect.poll(() => shown(their)).toBe(SHARED.length)
  expect((await look(their, 'rocket launch'))[0]).toBe(ROCKET)
  expect((await look(their, 'beach at sunrise'))[0]).toBe(BEACH)

  // Whatever is looked for: in the album its three photos, elsewhere their own.
  const shared = new Set(SHARED.map((name) => mine.get(name)!))
  const theirOwn = new Set(partners.values())
  for (const [text] of [...TEXTS, ['a person'], ['alligator'], [stem(COFFEE)]] as Array<[string]>) {
    const inside = await search(their, { text, filter: { albumId: album }, limit: 500 })
    expect(inside.answer, text).toMatchObject({ indexed: SHARED.length, total: SHARED.length })
    expect(inside.answer.items.filter((i) => !shared.has(i.asset.id)), `“${text}” in the album`).toEqual([])
    for (const { asset } of inside.answer.items) expect(asset.mine, 'whose photo it is').toBe(false)
    const outside = await search(their, { text, limit: 500 })
    expect(outside.answer, text).toMatchObject({ indexed: partnersUploads.length, total: partnersUploads.length })
    expect(outside.answer.items.filter((i) => !theirOwn.has(i.asset.id)), `“${text}” in the own library`).toEqual([])
  }
  // Like a shared photo: among their own. Like one that is not shared: there is no such photo.
  const like = await search(their, { similarTo: mine.get('IMG_0201.jpg')! })
  expect(like.status, like.text).toBe(200)
  expect(like.answer.items.filter((i) => !theirOwn.has(i.asset.id))).toEqual([])
  expect((await search(their, { similarTo: mine.get(CAT)! })).status).toBe(404)
  // And the owner does not find the partner's.
  const alligator = await search(page, { text: 'alligator', limit: 500 })
  expect(alligator.answer.items.map((i) => i.asset.id).filter((id) => ![...mine.values()].includes(id))).toEqual([])
})

test('the partner has people of their own, and learns nothing of the owner’s', async () => {
  test.skip(!PEOPLE)
  test.setTimeout(8 * 60_000)
  const { page } = own
  const their = theirs.page
  const owners = await people(page)
  const known = await groupOf(page, 'glover')
  const [face] = await facesOf(page, known.person.id)
  await grouped(their, partnersUploads.length)
  printFaces(partners, await groups(their, partners))
  // Three photos of somebody who has a group in the owner's library too: another person here, without a name.
  const meir = await groupOf(their, 'meir', partners)
  expect(owners.map((p) => p.id)).not.toContain(meir.person.id)
  expect((await people(their)).filter((p) => p.name !== null)).toEqual([])
  await their.goto('/people')
  await expect(card(their, meir.person.id)).toBeVisible()
  await expect(their.locator('.person-card')).toHaveCount((await people(their)).length)

  // The photo of the named person is shared. Who is on it is not.
  const photo = mine.get('IMG_0201.jpg')!
  expect(await facesIn(their, photo)).toEqual([])
  for (const path of [`/people/${known.person.id}`, `/people/${known.person.id}/faces`, `/faces/${face!.id}/picture`, `/faces/${known.person.coverFaceId}/picture`]) {
    expect(await status(their, path), path).toBe(404)
  }
  for (const [method, path, data] of [
    ['patch', `/people/${known.person.id}`, { name: 'Mine now' }],
    ['post', '/people/merge', { targetId: meir.person.id, sourceIds: [known.person.id] }],
    ['post', '/faces/move', { faceIds: [face!.id], personId: meir.person.id }],
    ['delete', `/faces/${face!.id}`, undefined],
    ['delete', `/people/${known.person.id}`, undefined],
  ] as const) {
    expect((await their.request[method](`/api${path}`, { headers: WRITES, data })).status(), `${method} ${path}`).toBe(404)
  }
  // Asking an album of somebody else who is in it is refused, not answered.
  const asked = await search(their, { text: 'portrait', filter: { albumId: album, personIds: [known.person.id] } })
  expect(asked.status, asked.text).toBe(422)
  expect(asked.text).toContain('people_not_here')
  await their.goto(`/shared/${album}?open=${photo}`)
  await expect(their.getByRole('dialog').first()).toBeVisible()
  await expect(their.getByRole('region', { name: 'People' })).toHaveCount(0)
  await their.goto(`/shared/${album}`)
  await expect.poll(() => shown(their)).toBe(SHARED.length)
  await expect(their.getByRole('button', { name: /^People/ })).toHaveCount(0)
  const told = JSON.stringify([saidToPartner, await people(their), await get(their, '/people/suggestions'), await get(their, `/assets/${photo}`)])
  expect(told, 'the name the owner gave').not.toContain(SECRET_NAME)
  for (const { id } of owners) expect(told, 'a person of the owner').not.toContain(id)
  // Nothing of it went through, and no group spans two libraries.
  expect(await people(page)).toEqual(owners)
  expect(count('faces f JOIN people p ON p.id = f.person_id WHERE f.library_id <> p.library_id')).toBe(0)
})

test('an album that is no longer shared is no longer searched', async () => {
  await send(own.page, 'delete', `/albums/${album}/shares/${share}`)
  expect((await search(theirs.page, { text: 'rocket launch', filter: { albumId: album } })).status).toBe(404)
  expect((await search(theirs.page, { similarTo: mine.get(ROCKET)! })).status).toBe(404)
})

// --- gone is gone, and a restart ----------------------------------------------------------------------------------------

test('a photo that is deleted for good is forgotten', async () => {
  const { page } = own
  const [coffee, tree] = [mine.get(COFFEE)!, mine.get(TREE)!]
  const names = async (text: string) => (await search(page, { text, limit: 500 })).answer.items.map((i) => i.asset.fileName)
  expect(await names('cup of coffee')).toContain(COFFEE)
  expect(await names('astronaut in a white spacesuit')).toContain(TREE)
  const before = PEOPLE ? await groupOf(page, 'glover') : null
  const crops = sql<{ key: string }>(`SELECT o.key FROM faces f JOIN stored_objects o ON o.id = f.crop_object_id WHERE f.asset_id = '${tree}'`).map((o) => o.key)
  if (PEOPLE) expect(inBucket(crops).length, 'the face pictures are in the bucket').toBe(crops.length)

  // In the Trash it counts nowhere already.
  await send(page, 'post', '/assets/trash', { assetIds: [coffee, tree] })
  expect(await names('cup of coffee')).not.toContain(COFFEE)
  expect((await search(page, { similarTo: coffee })).status).toBe(404)
  if (before) await expect.poll(async () => (await groupOf(page, 'glover')).person.count).toBe(before.person.count - 1)

  await send(page, 'post', '/trash/empty')
  const where = `WHERE asset_id IN ('${coffee}', '${tree}')`
  await expect.poll(() => count(`asset_vectors ${where}`) + count(`faces ${where}`), { timeout: 60_000 }).toBe(0)
  await expect.poll(() => inBucket(crops), { timeout: 60_000 }).toEqual([])
  expect(await names('cup of coffee')).not.toContain(COFFEE)
  expect(await names('astronaut in a white spacesuit')).not.toContain(TREE)
  for (const name of [COFFEE, TREE]) mine.delete(name)
  await looked(page, mine.size)
})

test('after a restart of the api and the worker everything still works', async () => {
  test.setTimeout(8 * 60_000)
  const { page } = own
  report('before the restart')
  tool('restart')
  const started = Date.now()
  const tries: string[] = []
  for (;;) {
    const { status, ms, answer, text } = await search(page, { text: 'a cat' })
    tries.push(status === 200 ? `${ms} ms ${answer.ready ? 'ready' : 'not ready'}` : `${ms} ms, ${status}`)
    if (status === 200 && answer.ready) {
      expect([CAT, CROP]).toContain(answer.items[0]?.asset.fileName)
      break
    }
    expect(Date.now() - started, `${tries.join(', ')}: ${text}`).toBeLessThan(60_000)
    await page.waitForTimeout(500)
  }
  measured(`the first search after a start of the api: right after ${Date.now() - started} ms (${tries.join('; ')})`)
  const next: number[] = []
  for (let i = 0; i < 10; i++) next.push((await search(page, { text: 'a cat on a chair' })).ms)
  measured(`the searches after it: ${spread(next)}`)

  await page.goto('/')
  expect([CAT, CROP]).toContain((await look(page, 'a cat'))[0])
  const before = PEOPLE ? await groupOf(page, 'meir') : null
  const later = pictures.filter((p) => p.library === 'later').map((p) => p.name)
  // Account in another tab, opened while there is nothing to do.
  const tab = await own.context.newPage()
  await tab.goto('/account')
  const line = account(tab).locator('.ml-status p').first()
  await expect(line).toHaveText(new RegExp(`${mine.size} of ${mine.size} photos`))
  await page.locator('input[type=file]').first().setInputFiles(later.map(file))
  await expect(page.getByText(/^Uploads finished/).first()).toBeVisible({ timeout: 60_000 })
  await looked(page, mine.size + later.length)
  // It asks every 25 s although there was nothing to do, and shows what came from another tab.
  await expect(line).toHaveText(new RegExp(`Up to date.*${mine.size + later.length} of ${mine.size + later.length} photos`), { timeout: 45_000 })
  await tab.close()
  mine = byName(await listAssets(page))
  expect((await look(page, 'horse'))[0]).toBe('IMG_0601.png')
  if (before) {
    await grouped(page, mine.size)
    expect((await groupOf(page, 'meir')).person.id).toBe(before.person.id)
    const now = (await facesOf(page, before.person.id)).map((f) => nameOf(f.assetId))
    tuned(now.includes('IMG_0305.jpg'), `a new photo of somebody known, IMG_0305.jpg, is not in her group: ${now.join(', ')}`)
  }
})

/** What the logs and the kernel say about time and memory so far. */
function report(when: string) {
  const all = jobs()
  for (const stage of ['thumb', 'preview', 'video', 'embed', 'faces', 'people-group']) {
    const done = all.filter((j) => j.stage === stage && j.outcome === 'succeeded').map((j) => j.duration_ms!)
    if (stage === 'embed') expect.soft(done.length, 'jobs of the search in the log').toBeGreaterThanOrEqual(uploaded.length)
    if (done.length === 0) continue
    // The first of each loads its model, and fetches it if nobody has yet.
    measured(`${when}: ${stage} jobs: the first ${done[0]} ms, then ${spread(done.slice(1))}`)
  }
  for (const p of sql<{ feature: string; items_timed: number; seconds: number; cpu_seconds: number }>('SELECT feature, items_timed, seconds, cpu_seconds FROM ml_progress')) {
    measured(`${when}: ${p.feature} without loading models: ${Math.round((p.seconds / p.items_timed) * 1000)} ms a photo, ${Math.round((p.cpu_seconds / p.items_timed) * 1000)} ms of processor time in the worker itself, ${p.items_timed} photos`)
  }
  for (const service of ['worker', 'api'] as const) {
    const { mib, tmpfsMib, oomKills, samples } = peak(service)
    measured(`${when}: memory of the ${service}: at most ${mib} MiB, of which files in memory ${tmpfsMib} MiB (${samples} samples)`)
    expect.soft(oomKills, `processes of the ${service} killed for memory`).toBe(0)
    expect.soft(samples, 'the memory was watched').toBeGreaterThan(20)
  }
}

// --- off, and nothing left ----------------------------------------------------------------------------------------------

test('people turned off and deleted: nothing is left', async () => {
  test.skip(!PEOPLE)
  const { page } = own
  const crops = sql<{ key: string }>("SELECT key FROM stored_objects WHERE role = 'facecrop'").map((o) => o.key)
  expect(crops.length).toBeGreaterThan(5)
  expect(inBucket(crops).length).toBe(crops.length)
  const had = { people: count('people'), faces: count('faces') }
  await page.goto('/account')
  await account(page).getByRole('switch', { name: 'People, for everybody on this server' }).click()
  await page.getByRole('dialog', { name: 'Turn off people for everybody?' }).getByRole('button', { name: 'Turn off and delete' }).click()
  const done = page.getByRole('dialog', { name: 'Turned off and deleted' })
  await expect(done).toContainText(`${had.people} people`, { timeout: 60_000 })
  await expect(done).toContainText(`${had.faces} faces`)
  await done.getByRole('button', { name: 'Done' }).click()
  await expect(page.getByRole('link', { name: 'People' })).toHaveCount(0)
  for (const table of ['people', 'faces', 'face_vectors', 'face_not_person', 'people_apart', 'people_merges', "stored_objects WHERE role = 'facecrop'"]) {
    await expect.poll(() => count(table), { message: table, timeout: 60_000 }).toBe(0)
  }
  await expect.poll(() => inBucket(crops), { timeout: 60_000 }).toEqual([])
  expect((await ml(page)).people).toMatchObject({ available: true, on: false, state: 'off' })
  expect((await ml(theirs.page)).people).toMatchObject({ on: null, state: 'off' })
  // Search goes on.
  expect((await search(page, { text: 'a cat' })).answer.items.length).toBeGreaterThan(0)
})

test('search turned off and deleted: nothing is left, and names are still found', async () => {
  test.setTimeout(6 * 60_000)
  const { page } = own
  const photos = sql<{ n: number }>('SELECT count(DISTINCT asset_id) AS n FROM asset_vectors')[0]!.n
  await page.goto('/account')
  await account(page).getByRole('button', { name: 'Delete search data' }).click()
  await page.getByRole('dialog', { name: 'Delete search data?' }).getByRole('button', { name: 'Delete' }).click()
  const done = page.getByRole('dialog', { name: 'Turned off and deleted' })
  await expect(done).toContainText(/the numeric descriptions of \d+ photos/)
  const said = Number(/descriptions of (\d+) photos/.exec((await done.textContent())!)![1])
  expect(said, 'a video counts once, although it has three vectors').toBe(photos)
  await done.getByRole('button', { name: 'Done' }).click()
  await expect(account(page).getByRole('switch', { name: 'Search by description' })).not.toBeChecked()
  expect(count('asset_vectors')).toBe(0)
  for (const { page: one } of [own, theirs]) {
    const answer = await search(one, { text: 'a cat' })
    expect(answer.status).toBe(404)
    expect(answer.text).toContain('search_off')
    expect((await ml(one)).search.state).toBe('off')
  }
  await page.goto('/')
  await expect.poll(() => shown(page)).toBe(mine.size)
  await box(page).fill(stem(CAT))
  await box(page).press('Enter')
  await expect.poll(() => shown(page)).toBe(1)
  await expect(box(page)).not.toHaveAttribute('placeholder', /dog on a beach/)

  // On again: every photo is looked at anew, without anybody asking for it.
  await page.goto('/account')
  await account(page).getByRole('switch', { name: 'Search by description' }).click()
  await looked(page, mine.size)
  await page.goto('/')
  expect([CAT, CROP]).toContain((await look(page, 'a cat'))[0])
  report('at the end')
})

test('the thresholds tell these people apart', () => {
  test.skip(!PEOPLE)
  expect(untuned).toEqual([])
})
