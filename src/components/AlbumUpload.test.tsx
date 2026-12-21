import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { AlbumAdds } from '../upload/albumAdds'
import type { UploadItemView, UploadSnapshot } from '../upload/engine'
import { AlbumUploadButton, AlbumUploadProgress, type AlbumUploads } from './AlbumUpload'

const item = (over: Partial<UploadItemView>): UploadItemView => ({
  id: 'i1',
  name: 'beach.jpg',
  relativePath: null,
  size: 1000,
  type: 'image/jpeg',
  state: 'uploading',
  bytesDone: 500,
  percent: 50,
  speed: 0,
  etaSeconds: null,
  error: null,
  assetId: null,
  albumId: 'al1',
  waiting: null,
  partsDone: 0,
  partsTotal: 0,
  file: null,
  ...over,
})

const snapshot = (items: UploadItemView[]) => ({ items, summary: {} }) as unknown as UploadSnapshot

function uploads(items: UploadItemView[], waiting = 0): AlbumUploads {
  const adds = { subscribe: () => () => {}, pendingFor: () => waiting } as unknown as AlbumAdds
  return { add: vi.fn(), setDropTarget: vi.fn(), snapshot: snapshot(items), adds }
}

describe('AlbumUploadProgress', () => {
  it('shows the files going into this album, with a progress bar', () => {
    render(
      <AlbumUploadProgress
        albumId="al1"
        uploads={uploads([
          item({ id: 'a', state: 'done', bytesDone: 1000, percent: 100 }),
          item({ id: 'b', state: 'duplicate', bytesDone: 1000, percent: 100 }),
          item({ id: 'c', bytesDone: 0 }),
          item({ id: 'd', albumId: null, bytesDone: 0 }), // the library, not this album
        ])}
      />,
    )
    expect(screen.getByText('Uploading to this album: 2 of 3 files done')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: 'Upload progress for this album' })).toHaveAttribute('aria-valuenow', '66')
  })

  it('says when finished uploads are still being added, and is gone when there is nothing to show', () => {
    const { rerender, container } = render(<AlbumUploadProgress albumId="al1" uploads={uploads([item({ state: 'done' })], 2)} />)
    expect(screen.getByText('Adding 2 photos to this album…')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).toBeNull()
    rerender(<AlbumUploadProgress albumId="al1" uploads={uploads([item({ state: 'done' })], 0)} />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe('AlbumUploadButton', () => {
  it('queues the chosen files for the album and is the drop target while shown', async () => {
    const target = uploads([])
    const { unmount, container } = render(<AlbumUploadButton uploads={target} album={{ id: 'al1', name: 'Goa' }} />)
    expect(target.setDropTarget).toHaveBeenCalledWith({ id: 'al1', name: 'Goa' })
    const file = new File(['x'], 'a.jpg', { type: 'image/jpeg' })
    await userEvent.upload(container.querySelector('input[type=file]') as HTMLInputElement, file)
    expect(target.add).toHaveBeenCalledWith([file], 'al1')
    expect(screen.getByRole('button', { name: 'Upload to this album' })).toBeInTheDocument()
    unmount()
    expect(target.setDropTarget).toHaveBeenLastCalledWith(null)
  })
})
