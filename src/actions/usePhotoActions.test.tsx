import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Toast } from '../components/Toast'
import { useToast } from '../hooks/useToast'
import type { LibraryStore } from '../store/types'
import type { Photo } from '../types'
import { usePhotoActions } from './usePhotoActions'

const photo = (id: string, favorite = false): Photo => ({ id, name: id, url: '', createdAt: 0, favorite, album: '' })

function fakeStore(photos: Photo[], over: Partial<LibraryStore> = {}) {
  const byId = new Map(photos.map((p) => [p.id, p]))
  return {
    mode: 'server',
    canRestore: false,
    photo: (id: string) => byId.get(id),
    toggleFavorite: vi.fn((id: string) => byId.set(id, { ...byId.get(id)!, favorite: !byId.get(id)!.favorite })),
    removePhotos: vi.fn(),
    restorePhotos: vi.fn(async () => {}),
    albums: () => [],
    albumName: () => 'Goa',
    ...over,
  } as unknown as LibraryStore
}

function Harness({ store, ids }: { store: LibraryStore; ids: string[] }) {
  const [toast, setToast, dismiss] = useToast()
  const actions = usePhotoActions(store, setToast)
  return (
    <>
      <button onClick={() => actions.favorite(ids)}>favorite</button>
      <button onClick={() => actions.moveToTrash(ids)}>trash</button>
      {actions.dialogs}
      {toast && <Toast message={toast.message} action={toast.action} onDismiss={dismiss} />}
    </>
  )
}

describe('usePhotoActions', () => {
  it('favorites the ones that are not, and unfavorites all when all are', async () => {
    const store = fakeStore([photo('a', true), photo('b'), photo('c')])
    const user = userEvent.setup()
    render(<Harness store={store} ids={['a', 'b', 'c']} />)
    await user.click(screen.getByRole('button', { name: 'favorite' }))
    expect(vi.mocked(store.toggleFavorite).mock.calls).toEqual([['b'], ['c']])
    expect(screen.getByRole('status')).toHaveTextContent('Added 2 photos to favorites')
    await user.click(screen.getByRole('button', { name: 'favorite' }))
    expect(vi.mocked(store.toggleFavorite).mock.calls.slice(2)).toEqual([['a'], ['b'], ['c']])
    expect(screen.getByRole('status')).toHaveTextContent('Removed 3 photos from favorites')
  })

  it('offers Undo after Move to Trash once the server can restore (OP-031)', async () => {
    const store = fakeStore([photo('a'), photo('b')], { canRestore: true })
    const user = userEvent.setup()
    render(<Harness store={store} ids={['a', 'b']} />)
    await user.click(screen.getByRole('button', { name: 'trash' }))
    const confirm = screen.getByRole('dialog', { name: 'Move 2 photos to Trash?' })
    expect(confirm).toHaveTextContent('They disappear from your library, favorites and albums.')
    await user.click(within(confirm).getByRole('button', { name: 'Move to Trash' }))
    expect(store.removePhotos).toHaveBeenCalledWith(['a', 'b'])
    await user.click(within(screen.getByRole('status')).getByRole('button', { name: 'Undo' }))
    expect(store.restorePhotos).toHaveBeenCalledWith(['a', 'b'])
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Restored 2 photos'))
  })

  it('removes at once in the browser-only library, as before', async () => {
    const store = fakeStore([photo('a')], { mode: 'local' } as Partial<LibraryStore>)
    const user = userEvent.setup()
    render(<Harness store={store} ids={['a']} />)
    await user.click(screen.getByRole('button', { name: 'trash' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(store.removePhotos).toHaveBeenCalledWith(['a'])
    expect(screen.getByRole('status')).toHaveTextContent('Moved out of your library')
  })
})
