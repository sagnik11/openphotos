import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { AssetRow } from '../store/api'
import { rowToPhoto } from '../store/rows'
import { row } from '../test/library'
import { renderApp } from '../test/renderApp'
import { mockServer, signedInRoutes } from '../test/server'
import { suggestBest } from './review'

// Reviewing similar photos (OP-066), against a mocked server.

const shot = (id: string, over: Partial<AssetRow> = {}) =>
  row({ id, sortKey: `2024-05-01T09:00:00.${id.padStart(6, '0')}`, fileName: `DSC_${id}.jpg`, width: 6000, height: 4000, bytes: 1000, ...over })

const pair = { id: 'raw', fileName: 'DSC_3.NEF', mime: 'image/x-nikon-nef', isRaw: true, original: null }

describe('the suggestion', () => {
  const best = (...rows: AssetRow[]) => suggestBest(rows.map(rowToPhoto))?.id

  it('prefers a favorite, then pixels, then a RAW, then bytes, then the first', () => {
    expect(best(shot('1'), shot('2', { favorite: true, width: 100, height: 100 }), shot('3', { bytes: 9000 }))).toBe('2')
    expect(best(shot('1', { width: 1000, height: 800, bytes: 9000 }), shot('2'))).toBe('2')
    expect(best(shot('1', { bytes: 9000 }), shot('2', { pair }))).toBe('2')
    expect(best(shot('1'), shot('2', { bytes: 1001 }), shot('3'))).toBe('2')
    expect(best(shot('1'), shot('2'))).toBe('1')
    expect(best(shot('1', { width: null, height: null }), shot('2'))).toBe('2')
    expect(best()).toBeUndefined()
  })
})

type Resolve = { keep: string[]; trash: string[] }

const totals = (groups: string[][]) => ({ groups, totalGroups: groups.length, totalPhotos: groups.flat().length })

function serve(
  rows: AssetRow[],
  groups: string[][],
  resolve: () => { status?: number; body?: unknown } = () => ({ body: { count: 1 } }),
  shots?: () => { state: 'off' | 'loading' | 'ready'; groups: string[][]; unseen?: number },
) {
  let left = groups
  const server = mockServer({
    ...signedInRoutes(),
    'GET /api/duplicates': () => ({
      body: { ...totals(left), compared: 40, waiting: 0, ...(shots && { shots: { unseen: 0, ...shots(), ...totals(shots().groups) } }) },
    }),
    'POST /api/assets/rows': ({ body }) => {
      const { ids } = body as { ids: string[] }
      const items = rows.filter((r) => ids.includes(r.id))
      return { body: { items, missing: ids.filter((id) => !items.some((r) => r.id === id)), syncToken: '0' } }
    },
    'POST /api/duplicates/resolve': ({ body }) => {
      const answer = resolve()
      const { keep } = body as Resolve
      if ((answer.status ?? 200) === 200) left = left.filter((g) => !g.includes(keep[0]!))
      return answer
    },
    'POST /api/assets/restore': { body: { count: 1 } },
  })
  return { ...server, sent: () => server.find('POST', '/api/duplicates/resolve').map((c) => c.body as Resolve) }
}

const group = (name: RegExp) => screen.findByRole('region', { name })
const keepBox = (within_: HTMLElement, file: string) => within(within_).getByRole('checkbox', { name: `Keep ${file}` })

describe('the page', () => {
  it('trashes the others only after a confirmation that says how many, and can undo it', async () => {
    const user = userEvent.setup()
    const server = serve([shot('1'), shot('2', { favorite: true }), shot('3', { pair })], [['1', '2', '3']])
    renderApp('/duplicates')
    const g = await group(/^3 similar photos/)
    expect(screen.getByText('1 group with 3 photos.')).toBeInTheDocument()
    expect(keepBox(g, 'DSC_2.jpg')).toBeChecked()
    expect(keepBox(g, 'DSC_1.jpg')).not.toBeChecked()

    await user.click(within(g).getByRole('button', { name: 'Keep 1, move 2 to Trash' }))
    let dialog = screen.getByRole('dialog', { name: 'Move 2 photos to Trash?' })
    expect(dialog).toHaveTextContent('You keep 1 photo of this group.')
    expect(dialog).toHaveTextContent('A RAW file goes to the Trash with its JPEG.')
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(server.sent()).toEqual([])

    await user.click(within(g).getByRole('button', { name: 'Keep 1, move 2 to Trash' }))
    dialog = screen.getByRole('dialog', { name: 'Move 2 photos to Trash?' })
    await user.click(within(dialog).getByRole('button', { name: 'Move to Trash' }))
    await waitFor(() => expect(server.sent()).toEqual([{ keep: ['2'], trash: ['1', '3'] }]))
    expect(await screen.findByText('Moved 2 photos to Trash')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /similar photos/ })).toBeNull()
    expect(screen.getByRole('heading', { name: 'No similar photos to review' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/restore').map((c) => c.body)).toEqual([{ assetIds: ['1', '3'] }]))
  })

  it('keeps what was chosen, and never offers to trash a whole group', async () => {
    const user = userEvent.setup()
    const server = serve([shot('1'), shot('2'), shot('3')], [['1', '2', '3']])
    renderApp('/duplicates')
    const g = await group(/^3 similar photos/)
    await user.click(keepBox(g, 'DSC_1.jpg'))
    expect(within(g).queryByRole('button', { name: /to Trash/ })).toBeNull()
    expect(within(g).getByText('Choose at least one photo to keep.')).toBeInTheDocument()
    await user.click(keepBox(g, 'DSC_2.jpg'))
    await user.click(keepBox(g, 'DSC_3.jpg'))
    expect(within(g).getByRole('button', { name: 'Keep 2, move 1 to Trash' })).toBeInTheDocument()
    await user.click(within(g).getByRole('button', { name: 'Keep all' }))
    await waitFor(() => expect(server.sent()).toEqual([{ keep: ['1', '2', '3'], trash: [] }]))
  })

  it('keeps the group when the server refuses, and asks again when a photo is gone', async () => {
    const user = userEvent.setup()
    let answer: { status: number; body: unknown } = { status: 503, body: { detail: { code: 'busy', message: 'Busy.' } } }
    const server = serve([shot('1'), shot('2')], [['1', '2']], () => answer)
    renderApp('/duplicates')
    await user.click(within(await group(/^2 similar photos/)).getByRole('button', { name: 'Keep all' }))
    expect(await screen.findByText('That did not work. Nothing was moved.')).toBeInTheDocument()
    expect(await group(/^2 similar photos/)).toBeInTheDocument()

    answer = { status: 409, body: { detail: { code: 'keep_gone', message: 'Gone.' } } }
    await user.click(within(await group(/^2 similar photos/)).getByRole('button', { name: 'Keep all' }))
    expect(await screen.findByText(/no longer in your library\. Nothing was moved\./)).toBeInTheDocument()
    await waitFor(() => expect(server.find('GET', '/api/duplicates')).toHaveLength(2))
  })

  it('leaves out a photo that went away since, and a group of which one is left', async () => {
    serve([shot('1'), shot('2'), shot('4')], [['1', '2', '3'], ['4', '5']])
    renderApp('/duplicates')
    expect(await group(/^2 similar photos/)).toBeInTheDocument()
    expect(screen.getAllByRole('region', { name: /similar photo/ })).toHaveLength(1)
  })

  it('shows ten groups at first and fetches rows only for those', async () => {
    const user = userEvent.setup()
    const rows = Array.from({ length: 24 }, (_, i) => shot(String(i)))
    const server = serve(rows, Array.from({ length: 12 }, (_, i) => [String(2 * i), String(2 * i + 1)]))
    renderApp('/duplicates')
    const shown = () => document.querySelectorAll('.similar-group')
    await waitFor(() => expect(shown()).toHaveLength(10))
    expect((server.find('POST', '/api/assets/rows').at(-1)!.body as { ids: string[] }).ids).toHaveLength(20)
    await user.click(screen.getByRole('button', { name: 'Show more groups' }))
    await waitFor(() => expect(shown()).toHaveLength(12))
    expect((server.find('POST', '/api/assets/rows').at(-1)!.body as { ids: string[] }).ids).toHaveLength(4)
  })

  it('compares two photos side by side and steps through the others', async () => {
    const user = userEvent.setup()
    serve([shot('1'), shot('2', { favorite: true }), shot('3')], [['1', '2', '3']])
    renderApp('/duplicates')
    const g = await group(/^3 similar photos/)
    await user.click(within(g).getByRole('button', { name: 'Compare DSC_1.jpg' }))
    const dialog = screen.getByRole('dialog', { name: 'Compare' })
    const names = () => within(dialog).getAllByRole('checkbox').map((c) => c.closest('label')!.textContent)
    expect(names()).toEqual(['Keep DSC_2.jpg', 'Keep DSC_1.jpg'])
    await user.click(within(dialog).getByRole('button', { name: 'Next' }))
    expect(names()).toEqual(['Keep DSC_2.jpg', 'Keep DSC_3.jpg'])
    await user.click(within(dialog).getByRole('checkbox', { name: 'Keep DSC_3.jpg' }))
    await user.keyboard('{ArrowLeft}')
    expect(names()).toEqual(['Keep DSC_2.jpg', 'Keep DSC_1.jpg'])
    // The row of thumbnails goes straight to one, and says which are kept.
    const strip = within(dialog).getByRole('list', { name: 'Photos of this group' })
    expect(within(strip).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'Show DSC_1.jpg',
      'DSC_2.jpg, which the others are compared with(kept)',
      'Show DSC_3.jpg(kept)',
    ])
    await user.click(within(strip).getByRole('button', { name: /DSC_3/ }))
    expect(names()).toEqual(['Keep DSC_2.jpg', 'Keep DSC_3.jpg'])
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    expect(within(g).getByRole('button', { name: 'Keep 2, move 1 to Trash' })).toBeInTheDocument()
  })

  it('goes through a series of twelve with the better one staying', async () => {
    const user = userEvent.setup()
    const ids = Array.from({ length: 12 }, (_, i) => String(i + 1))
    serve(ids.map((id) => shot(id)), [], undefined, () => ({ state: 'ready', groups: [ids] }))
    renderApp('/duplicates')
    const g = await group(/^12 similar shots/)
    await user.click(within(g).getByRole('button', { name: 'Compare DSC_1.jpg' }))
    const dialog = screen.getByRole('dialog', { name: 'Compare' })
    const names = () => within(dialog).getAllByRole('checkbox').map((c) => c.closest('label')!.textContent!.replace(/^Keep DSC_|\.jpg$/g, ''))
    expect(names()).toEqual(['2', '1'])
    await user.keyboard('{ArrowRight}{ArrowRight}')
    expect(names()).toEqual(['2', '4'])
    // The fourth is better: it stays, and the fifth is next, not the first again.
    await user.click(within(dialog).getByRole('button', { name: 'Compare with this one' }))
    expect(names()).toEqual(['4', '5'])
    expect(within(dialog).getByRole('status')).toHaveTextContent('Comparing with 4 of 11 other photos')
    await user.click(within(dialog).getByRole('checkbox', { name: 'Keep DSC_4.jpg' }))
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    expect(within(g).getByRole('button', { name: 'Keep 1, move 11 to Trash' })).toBeInTheDocument()
  })

  it('says when it could not load, and tries again', async () => {
    const user = userEvent.setup()
    const server = serve([], [])
    const working = server.routes['GET /api/duplicates']!
    server.routes['GET /api/duplicates'] = { status: 500, body: {} }
    renderApp('/duplicates')
    expect(await screen.findByText('Your photos could not be compared.')).toBeInTheDocument()
    server.routes['GET /api/duplicates'] = working
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText(/^40 photos were compared\./)).toBeInTheDocument()
  })
})

describe('similar shots', () => {
  afterEach(() => vi.useRealTimers())
  const rows = () => ['1', '2', '3', '4', '5'].map((id) => shot(id, id === '4' ? { favorite: true } : {}))

  it('are apart from the nearly identical ones, with nothing chosen and nothing suggested', async () => {
    const user = userEvent.setup()
    const server = serve(rows(), [['1', '2']], undefined, () => ({ state: 'ready', groups: [['3', '4', '5']], unseen: 7 }))
    renderApp('/duplicates')
    const near = await screen.findByRole('region', { name: 'Nearly identical' })
    const shots = screen.getByRole('region', { name: 'Similar shots' })
    expect(await within(near).findAllByText('Suggested')).toHaveLength(1)
    expect(within(shots).queryByText('Suggested')).toBeNull()
    for (const box of within(shots).getAllByRole('checkbox')) expect(box).not.toBeChecked()
    expect(within(shots).queryByRole('button', { name: /to Trash/ })).toBeNull()
    expect(within(shots).getByText('Tick the photos you want to keep.')).toBeInTheDocument()
    expect(screen.getByText(/^1 group with 2 photos\. 1 group of similar shots with 3 photos\. Smart search has not looked at 7 photos yet/)).toBeInTheDocument()

    await user.click(within(shots).getByRole('checkbox', { name: 'Keep DSC_4.jpg' }))
    await user.click(within(shots).getByRole('button', { name: 'Keep 1, move 2 to Trash' }))
    expect(server.sent()).toEqual([])
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Move to Trash' }))
    await waitFor(() => expect(server.sent()).toEqual([{ keep: ['4'], trash: ['3', '5'] }]))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Similar shots' })).toBeNull())
    expect(near).toBeInTheDocument()
  })

  it('come when the server has read them, but not under the hands of the user', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    let state: 'loading' | 'ready' = 'loading'
    const server = serve(rows(), [['1', '2']], undefined, () => ({ state, groups: state === 'ready' ? [['3', '4', '5']] : [] }))
    const { unmount } = renderApp('/duplicates')
    await group(/^2 similar photos/)
    expect(screen.getByText('Still looking for similar shots…')).toBeInTheDocument()
    state = 'ready'
    await vi.advanceTimersByTimeAsync(4_000)
    expect(await screen.findByRole('region', { name: 'Similar shots' })).toBeInTheDocument()
    expect(server.find('GET', '/api/duplicates')).toHaveLength(2)
    unmount()

    state = 'loading'
    renderApp('/duplicates')
    await user.click(keepBox(await group(/^2 similar photos/), 'DSC_2.jpg'))
    state = 'ready'
    await vi.advanceTimersByTimeAsync(4_000)
    expect(await screen.findByText('Similar shots were found.')).toBeInTheDocument()
    expect(keepBox(await group(/^2 similar photos/), 'DSC_2.jpg')).toBeChecked()
    expect(screen.queryByRole('region', { name: 'Similar shots' })).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Show them' }))
    expect(await screen.findByRole('region', { name: 'Similar shots' })).toBeInTheDocument()
  })
})
