import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { UploadItemView, UploadSnapshot, UploadSummary } from '../upload/engine'
import type { UploadActions } from '../upload/useUploads'
import { UploadAnnouncer, UploadPanel } from './UploadPanel'

const item = (over: Partial<UploadItemView>): UploadItemView => ({
  id: 'i1',
  name: 'beach.jpg',
  relativePath: null,
  size: 4_000_000,
  type: 'image/jpeg',
  state: 'uploading',
  bytesDone: 1_000_000,
  percent: 25,
  speed: 500_000,
  etaSeconds: 6,
  error: null,
  assetId: null,
  albumId: null,
  waiting: null,
  partsDone: 1,
  partsTotal: 4,
  file: null,
  ...over,
})

function snapshot(items: UploadItemView[], over: Partial<UploadSummary> = {}): UploadSnapshot {
  return {
    items,
    summary: {
      total: items.length,
      queued: 0,
      active: items.filter((i) => i.state === 'uploading').length,
      paused: items.filter((i) => i.state === 'paused').length,
      done: items.filter((i) => i.state === 'done').length,
      duplicate: 0,
      failed: items.filter((i) => i.state === 'failed').length,
      interrupted: items.filter((i) => i.state === 'interrupted').length,
      busy: items.some((i) => i.state === 'uploading'),
      bytesTotal: 4_000_000,
      bytesDone: 1_000_000,
      percent: 25,
      speed: 500_000,
      etaSeconds: 6,
      offline: false,
      storage: null,
      ...over,
    },
  }
}

const actions = (): UploadActions => ({
  pause: vi.fn(),
  resume: vi.fn(),
  cancel: vi.fn(),
  retry: vi.fn(),
  pauseAll: vi.fn(),
  resumeAll: vi.fn(),
  cancelAll: vi.fn(),
  clearFinished: vi.fn(),
})

const renderPanel = (snap: UploadSnapshot, a = actions(), notice = null as never) =>
  render(<UploadPanel snapshot={snap} notice={notice} actions={a} onDismissNotice={() => {}} onSelectFiles={() => {}} />)

describe('UploadPanel', () => {
  it('renders nothing when there is nothing to show', () => {
    const { container } = renderPanel(snapshot([]))
    expect(container).toBeEmptyDOMElement()
  })

  it('is a named region with an overall progressbar in the header', () => {
    renderPanel(snapshot([item({})]))
    const region = screen.getByRole('region', { name: /Uploading 0 of 1/ })
    const overall = within(region).getByRole('progressbar', { name: 'Overall upload progress' })
    expect(overall).toHaveAttribute('aria-valuenow', '25')
    expect(overall).toHaveAttribute('aria-valuemin', '0')
    expect(overall).toHaveAttribute('aria-valuemax', '100')
    expect(overall).toHaveAttribute('aria-valuetext', expect.stringContaining('25%'))
  })

  it('gives each file a named progressbar, a status chip and keyboard-reachable controls', async () => {
    const a = actions()
    renderPanel(snapshot([item({})]), a)
    const bar = screen.getByRole('progressbar', { name: 'Upload progress of beach.jpg' })
    expect(bar).toHaveAttribute('aria-valuenow', '25')
    expect(bar).toHaveAttribute('aria-valuetext', expect.stringMatching(/25%, .* of /))
    expect(screen.getByText('Uploading', { selector: '.upload-status' })).toBeInTheDocument()

    const user = userEvent.setup()
    // Keyboard: the row's controls are real buttons, reached by Tab in document order.
    screen.getByRole('button', { name: 'Collapse uploads' }).focus()
    await user.tab()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Pause all' }))
    await user.keyboard('{Enter}')
    expect(a.pauseAll).toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Pause beach.jpg' }))
    expect(a.pause).toHaveBeenCalledWith('i1')
    await user.click(screen.getByRole('button', { name: 'Cancel beach.jpg' }))
    expect(a.cancel).toHaveBeenCalledWith('i1')
  })

  it('has no aria-valuenow while a file is being checked', () => {
    renderPanel(snapshot([item({ state: 'hashing', percent: 0, bytesDone: 0 })]))
    expect(screen.getByRole('progressbar', { name: /beach.jpg/ })).not.toHaveAttribute('aria-valuenow')
  })

  it('shows a failure with its reason and offers Retry only when retrying can help', async () => {
    const a = actions()
    renderPanel(
      snapshot([
        item({ id: 'f1', name: 'a.jpg', state: 'failed', error: { code: 'network', retryable: true } }),
        item({ id: 'f2', name: 'big.mov', state: 'failed', error: { code: 'too-large', maxBytes: 5_000_000_000, retryable: false } }),
      ]),
      a,
    )
    expect(screen.getByText(/connection dropped/)).toBeInTheDocument()
    expect(screen.getByText(/larger than the server accepts \(limit 5 GB\)/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Retry big.mov' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Retry a.jpg' }))
    expect(a.retry).toHaveBeenCalledWith('f1')
  })

  it('shows Resume for paused files and the finishing state as Saving', () => {
    renderPanel(snapshot([item({ id: 'p', name: 'p.jpg', state: 'paused' }), item({ id: 'v', name: 'v.mov', state: 'finishing' })]))
    expect(screen.getByRole('button', { name: 'Resume p.jpg' })).toBeInTheDocument()
    expect(screen.getByText('Saving…')).toBeInTheDocument()
  })

  it('offers Clear finished and calls it', async () => {
    const a = actions()
    renderPanel(snapshot([item({ state: 'done', percent: 100, bytesDone: 4_000_000 })], { done: 1, busy: false, active: 0 }), a)
    await userEvent.click(screen.getByRole('button', { name: 'Clear finished' }))
    expect(a.clearFinished).toHaveBeenCalled()
  })

  it('invites re-selecting files after a reload', async () => {
    const onSelect = vi.fn()
    render(
      <UploadPanel
        snapshot={snapshot([item({ state: 'interrupted', file: null })], { interrupted: 1, busy: false, active: 0 })}
        notice={null}
        actions={actions()}
        onDismissNotice={() => {}}
        onSelectFiles={onSelect}
      />,
    )
    expect(screen.getByRole('heading', { name: '1 upload interrupted' })).toBeInTheDocument()
    expect(screen.getByText(/Select the same files again to resume/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Select files' }))
    expect(onSelect).toHaveBeenCalled()
  })

  it('names every file that is not uploaded, with its type and the reason, and side files apart', () => {
    render(
      <UploadPanel
        snapshot={snapshot([])}
        notice={{
          id: 1,
          added: 0,
          resumed: 0,
          skipped: [
            { name: 'a.txt', reason: 'unsupported', type: 'TXT' },
            { name: 'C0001.MOV', reason: 'empty', type: 'MOV' },
            { name: 'C0001M01.XML', reason: 'side-file', type: 'XML' },
            { name: 'C0001.THM', reason: 'side-file', type: 'THM' },
          ],
        }}
        actions={actions()}
        onDismissNotice={() => {}}
        onSelectFiles={() => {}}
      />,
    )
    expect(screen.getByRole('heading', { name: '2 files are not being uploaded' })).toBeInTheDocument()
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'a.txt: TXT files are not supported',
      'C0001.MOV: the browser sees an empty file (0 bytes)',
    ])
    expect(screen.getByText(/Copy it to a folder on this computer first/)).toBeInTheDocument()
    expect(screen.getByText(/^2 side files from the camera or computer \(THM, XML\) left out/)).toBeInTheDocument()
  })

  it('shows how much of a large file is sent while it waits for the server', () => {
    renderPanel(snapshot([item({ name: 'C0001.MOV', size: 10e9, bytesDone: 3.1e9, speed: 0, etaSeconds: null, waiting: 'server' })]))
    expect(screen.getByText('Waiting for the server')).toBeInTheDocument()
    expect(screen.getByText('3.1 GB of 10 GB')).toBeInTheDocument()
  })

  it('collapses to a pill that keeps the heading and progress', async () => {
    renderPanel(snapshot([item({})]))
    await userEvent.click(screen.getByRole('button', { name: 'Collapse uploads' }))
    const toggle = screen.getByRole('button', { name: 'Expand uploads' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('list')).toBeNull()
    expect(screen.getByRole('progressbar', { name: 'Overall upload progress' })).toBeInTheDocument()
  })
})

describe('UploadAnnouncer', () => {
  it('is a polite live region that stays mounted and speaks at milestones', () => {
    const { rerender } = render(<UploadAnnouncer snapshot={snapshot([item({})], { percent: 10 })} notice={null} />)
    const region = screen.getByRole('status')
    expect(region).toHaveAttribute('aria-live', 'polite')
    expect(region).toHaveTextContent('')

    rerender(<UploadAnnouncer snapshot={snapshot([item({})], { percent: 12 })} notice={null} />)
    expect(region).toHaveTextContent('')
    rerender(<UploadAnnouncer snapshot={snapshot([item({})], { percent: 30 })} notice={null} />)
    expect(region).toHaveTextContent('25% uploaded')
    rerender(<UploadAnnouncer snapshot={snapshot([item({})], { percent: 31 })} notice={null} />)
    expect(region).toHaveTextContent('25% uploaded')
    act(() => {})
    rerender(<UploadAnnouncer snapshot={snapshot([item({})], { percent: 55 })} notice={null} />)
    expect(region).toHaveTextContent('50% uploaded')
  })

  it('announces the batch that was added', () => {
    const notice = { id: 1, added: 2, resumed: 0, skipped: [{ name: 'x.txt', reason: 'unsupported' as const, type: 'TXT' }] }
    render(<UploadAnnouncer snapshot={snapshot([])} notice={notice} />)
    expect(screen.getByRole('status')).toHaveTextContent('2 files added, 1 skipped')
  })
})

describe('after the last byte', () => {
  const done = (id: string) => item({ id, name: `${id}.jpg`, state: 'done', assetId: `asset-${id}`, percent: 100 })
  const finished = snapshot([done('a'), done('b'), done('c'), done('d')], { busy: false, active: 0 })
  const processing = new Map([['asset-a', 'processing'], ['asset-b', 'ready'], ['asset-c', 'failed']] as const)

  it('tells stored, processing, ready and no preview apart', () => {
    render(<UploadPanel snapshot={finished} notice={null} actions={actions()} onDismissNotice={() => {}} onSelectFiles={() => {}} processing={processing} />)
    const chips = [...document.querySelectorAll('.upload-status')].map((e) => e.textContent)
    expect(chips).toEqual(['Processing on the server', 'Ready', 'Stored, but no preview could be made', 'Uploaded'])
    expect(screen.getByRole('heading', { name: 'Uploaded. Getting 1 file ready' })).toBeInTheDocument()
    expect(screen.getByText(/You can close this tab/)).toBeInTheDocument()
  })

  it('says once that the server is done', () => {
    const said = 'The server is done preparing your uploaded files.'
    const { rerender } = render(<UploadAnnouncer snapshot={finished} notice={null} processing={processing} />)
    expect(screen.getByTestId('upload-live')).not.toHaveTextContent(said)
    rerender(<UploadAnnouncer snapshot={finished} notice={null} processing={new Map([['asset-a', 'ready']] as const)} />)
    expect(screen.getByTestId('upload-live')).toHaveTextContent(said)
  })

  it('stays quiet when the files were cleared from the list meanwhile', () => {
    const { rerender } = render(<UploadAnnouncer snapshot={finished} notice={null} processing={processing} />)
    rerender(<UploadAnnouncer snapshot={snapshot([], { busy: false })} notice={null} processing={new Map()} />)
    expect(screen.getByTestId('upload-live')).not.toHaveTextContent('The server is done')
  })
})
