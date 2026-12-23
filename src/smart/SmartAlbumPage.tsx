/**
 * The page of a smart album (OP-066): the photos its filter matches now, in the standard views. The filter is in the
 * URL like everywhere else, so the bar shows what the album is made of; changing it there changes only what is on
 * screen until "Save changes".
 */
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, Navigate, useNavigate, useParams } from 'react-router'
import { DeleteAlbum, RenameAlbum } from '../components/AlbumDialogs'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { activeFilterCount, writeFilters } from '../filters/model'
import { useFilters } from '../filters/useFilters'
import { LibraryPage, type LibraryContext } from '../pages/LibraryPage'
import { Button } from '../ui/Button'
import { LoadFailed, Loading } from '../ui/Loading'
import { deleteSmartAlbum, fromSaved, searchOf, toSaved, updateSmartAlbum, useSmartAlbums, type SmartAlbum } from './api'
import './smart.css'

export function SmartAlbumPage(props: LibraryContext) {
  const { t } = useTranslation()
  const { smartId = '' } = useParams()
  const { albums, status, reload, replace } = useSmartAlbums()
  if (props.store.mode !== 'server') return <NotFound />
  const album = albums.find((a) => a.id === smartId)
  if (album) return <SmartAlbumView key={album.id} album={album} onChanged={replace} {...props} />
  return (
    <section className="content">
      {status === 'loading' ? (
        <Loading shape="page" label={t('smart.loading')} />
      ) : status === 'failed' ? (
        <LoadFailed message={t('smart.loadFailed')} onRetry={reload} />
      ) : (
        <div className="empty" role="status">
          <Icon name="smart" />
          <h1>{t('smart.gone')}</h1>
          <Link className="btn btn--secondary" to="/albums">
            {t('smart.back')}
          </Link>
        </div>
      )}
    </section>
  )
}

function SmartAlbumView({ album, onChanged, ...ctx }: LibraryContext & { album: SmartAlbum; onChanged: (album: SmartAlbum) => void }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { state, search, set } = useFilters()
  const saved = useMemo(() => fromSaved(album), [album])
  const favorite = album.filter.favorite === true
  const [dialog, setDialog] = useState<'rename' | 'delete' | null>(null)
  const [saving, setSaving] = useState(false)

  // The plain address (typed, or a bookmark) gets the filter. Only on arrival: clearing the bar later leaves it empty.
  const bare = searchOf(state) === '' && searchOf(saved) !== ''
  const [arrived, setArrived] = useState(!bare)
  if (!bare && !arrived) setArrived(true)
  if (!arrived) return <Navigate to={{ search: writeFilters(new URLSearchParams(search), saved).toString() }} replace />

  const changed = searchOf(state) !== searchOf(saved)
  const missing = state.albums.filter((id) => album.missingAlbums.includes(id))

  async function save() {
    setSaving(true)
    try {
      onChanged(await updateSmartAlbum(album.id, { filter: toSaved(state, favorite), sort: state.sort }))
      ctx.setToast(t('smart.changesSaved', { name: album.name }))
    } catch {
      ctx.setToast(t('smart.saveFailed'))
    } finally {
      setSaving(false)
    }
  }
  /** A dialog's action: a failure says so and leaves the dialog open, to try again. */
  const orSay = (action: Promise<unknown>) =>
    action.then(
      () => {},
      (error: unknown) => {
        ctx.setToast(t('smart.saveFailed'))
        throw error
      },
    )

  const tools = (
    <>
      <div className="album-tools">
        {changed && (
          <>
            {(favorite || activeFilterCount(state) > 0) && missing.length === 0 && (
              <Button variant="primary" busy={saving} busyText={t('busy.saving')} onClick={() => void save()}>
                {t('smart.saveChanges')}
              </Button>
            )}
            <Button onClick={() => set(saved)}>{t('smart.undoChanges')}</Button>
          </>
        )}
        <Button variant="ghost" onClick={() => setDialog('rename')}>
          {t('albums.rename')}
        </Button>
        <Button variant="ghost" onClick={() => setDialog('delete')}>
          {t('albums.delete')}
        </Button>
      </div>
      {favorite && <p className="smart-note">{t('smart.ofFavorites')}</p>}
      {dialog === 'rename' && (
        <RenameAlbum album={album} onClose={() => setDialog(null)} onRename={(name) => orSay(updateSmartAlbum(album.id, { name }).then(onChanged))} />
      )}
      {dialog === 'delete' && (
        <DeleteAlbum
          album={album}
          body={t('smart.deleteBody')}
          onClose={() => setDialog(null)}
          onDelete={() => orSay(deleteSmartAlbum(album.id).then(() => navigate('/albums')))}
        />
      )}
    </>
  )

  if (missing.length > 0) {
    return (
      <section className="content">
        <div className="section-heading">
          <div>
            <Link className="back-link" to="/albums">
              {t('library.backToAlbums')}
            </Link>
            <p className="eyebrow">{t('smart.eyebrow')}</p>
            <h1>{album.name}</h1>
          </div>
        </div>
        {tools}
        <div className="empty" role="status">
          <Icon name="smart" />
          <h2>{t('smart.missing.title')}</h2>
          <p>{t('smart.missing.body')}</p>
          <Button onClick={() => set((s) => ({ ...s, albums: s.albums.filter((id) => !missing.includes(id)) }))}>{t('smart.missing.without')}</Button>
        </div>
      </section>
    )
  }
  return <LibraryPage {...ctx} view={favorite ? 'favorites' : 'photos'} smart={{ id: album.id, title: album.name, tools, changed }} />
}
