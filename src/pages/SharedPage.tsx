import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { Button } from '../ui/Button'
import type { LibraryContext } from './LibraryPage'

/** Set once the first-visit hint was dismissed (this browser). */
export const SHARED_HINT_KEY = 'openphotos.sharedHint'

function hintSeen(): boolean {
  try {
    return localStorage.getItem(SHARED_HINT_KEY) === '1'
  } catch {
    return false
  }
}

/**
 * Shared with me (`/shared`, SHR-5): the albums other people shared with the signed-in user, newest share first,
 * each with its cover, title, owner, photo count and what the user may do (view, or also add photos). An album opens
 * at `/shared/:albumId`, the same windowed grid as the user's own albums. The list follows live updates: an album
 * appears when it is shared and disappears when the share ends. The first visit explains what this page is.
 */
export function SharedPage({ store }: Pick<LibraryContext, 'store' | 'version'>) {
  const { t } = useTranslation()
  const search = useQuerySearch()
  const [hint, setHint] = useState(() => !hintSeen())
  const canShare = store.canShare
  useEffect(() => {
    // Fresh on every visit (someone may have accepted an invite in another tab), and live after that.
    if (canShare) void store.refreshShared()
  }, [store, canShare])
  if (!canShare) return <NotFound />

  const shared = store.sharedAlbums()
  const dismiss = () => {
    setHint(false)
    try {
      localStorage.setItem(SHARED_HINT_KEY, '1')
    } catch {
      // Storage blocked: the hint shows again next time, which is harmless.
    }
  }

  let body
  if (shared.albums.length > 0) {
    body = (
      <ul className="album-cards">
        {shared.albums.map((album) => (
          <li key={album.id}>
            <Link to={{ pathname: `/shared/${encodeURIComponent(album.id)}`, search }} className="album-card">
              <span className="album-card__cover">
                {album.coverUrl ? <img src={album.coverUrl} alt="" loading="lazy" decoding="async" /> : <Icon name="album" />}
              </span>
              <b>{album.name}</b>
              {album.ownerName && <span className="album-card__owner">{t('shared.by', { name: album.ownerName })}</span>}
              <span className="album-card__count">{t('library.photoCount', { count: album.count })}</span>
              <span className={album.role === 'contributor' ? 'badge badge--accent' : 'badge'}>
                {t(`shared.roles.${album.role === 'contributor' ? 'contributor' : 'viewer'}`)}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    )
  } else if (shared.error) {
    body = (
      <div className="library-status" role="alert">
        <p>{t('shared.loadFailed')}</p>
        <Button onClick={() => void store.refreshShared()}>{t('error.retry')}</Button>
      </div>
    )
  } else if (!shared.loaded) {
    body = (
      <p className="library-status" role="status">
        {t('shared.loading')}
      </p>
    )
  } else {
    body = (
      <div className="empty">
        <Icon name="shared" />
        <h2>{t('shared.empty.title')}</h2>
        <p>{t('shared.empty.body')}</p>
      </div>
    )
  }

  return (
    <section className="content">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('shared.eyebrow')}</p>
          <h1>{t('nav.shared')}</h1>
        </div>
        {shared.loaded && <p>{t('library.albumCount', { count: shared.albums.length })}</p>}
      </div>
      {hint && (
        <div className="shared-hint" role="note" aria-labelledby="shared-hint-title">
          <div>
            <h2 id="shared-hint-title">{t('shared.hint.title')}</h2>
            <p>{t('shared.hint.body')}</p>
          </div>
          <Button onClick={dismiss}>{t('shared.hint.dismiss')}</Button>
        </div>
      )}
      {body}
    </section>
  )
}
