import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import type { LibraryContext } from '../pages/LibraryPage'
import { rowToPhoto } from '../store/rows'
import { fetchRows } from '../timeline/indexLoader'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { duplicatesApi, type SimilarGroups } from './review'
import { SimilarGroup } from './SimilarGroup'
import './duplicates.css'

/** Groups shown at first, and added by "Show more". */
const PAGE = 10

/**
 * Similar photos (OP-066, `/duplicates`): groups of the user's own photos that look alike, with a suggestion which one
 * to keep. The server says only which ids belong together; the rows are fetched for the groups on the page. Nothing is
 * removed but by a confirmed decision about one group, and that goes to the Trash, with Undo.
 */
export function DuplicatesPage(props: LibraryContext) {
  if (props.store.mode !== 'server') return <NotFound />
  return <Review {...props} />
}

function Review({ store, setToast }: LibraryContext) {
  const { t } = useTranslation()
  const [found, setFound] = useState<SimilarGroups | null>(null)
  const [photos, setPhotos] = useState<ReadonlyMap<string, Photo>>(new Map())
  const [shown, setShown] = useState(PAGE)
  const [failed, setFailed] = useState(false)
  /** Goes up to ask again. */
  const [round, setRound] = useState(0)
  const page = useRef<HTMLElement>(null)
  /** The place of the group that was just decided. Its buttons are gone, so the group that took its place gets the focus. */
  const decided = useRef<number | null>(null)
  useEffect(() => {
    if (decided.current === null) return
    const headings = page.current?.querySelectorAll<HTMLElement>('.similar-group > h2')
    ;(headings?.[Math.min(decided.current, headings.length - 1)] ?? page.current?.querySelector('h1'))?.focus()
    decided.current = null
  }, [found])

  const reload = useCallback(() => {
    setFailed(false)
    setFound(null)
    setPhotos(new Map())
    setRound((n) => n + 1)
  }, [])

  useEffect(() => {
    const abort = new AbortController()
    duplicatesApi.list(abort.signal).then(setFound, () => {
      if (!abort.signal.aborted) setFailed(true)
    })
    return () => abort.abort()
  }, [round])

  const visible = found?.groups.slice(0, shown) ?? []
  // The first group on the page whose rows were not asked for yet starts the next request.
  const wanted = visible.flat().filter((id) => !photos.has(id)).join()
  useEffect(() => {
    if (!wanted || failed) return
    let current = true
    fetchRows(wanted.split(',')).then(
      ({ items, missing }) => {
        if (!current) return
        const gone = new Set(missing)
        setPhotos((now) => new Map([...now, ...items.map((row) => [row.id, rowToPhoto(row)] as const)]))
        // Trashed elsewhere since the list was made. One photo alone is not a group.
        if (gone.size) {
          setFound((now) => now && { ...now, groups: now.groups.map((g) => g.filter((id) => !gone.has(id))).filter((g) => g.length > 1) })
        }
      },
      () => current && setFailed(true),
    )
    return () => {
      current = false
    }
  }, [wanted, failed])

  async function resolve(group: string[], keep: string[], trash: string[]) {
    try {
      await duplicatesApi.resolve(keep, trash)
    } catch (error) {
      if (isApiError(error) && error.code === 'keep_gone') {
        setToast(t('duplicates.changed'))
        reload()
      } else setToast(t('duplicates.resolveFailed'))
      throw error
    }
    decided.current = ready.indexOf(group)
    setFound(
      (now) =>
        now && {
          ...now,
          groups: now.groups.filter((g) => g !== group),
          totalGroups: now.totalGroups - 1,
          totalPhotos: now.totalPhotos - group.length,
        },
    )
    if (trash.length === 0) return setToast(t('duplicates.kept', { count: keep.length }))
    void store.sync()
    setToast({
      message: t('trash.moved', { count: trash.length }),
      action: {
        label: t('action.undo'),
        onAction: () =>
          void store.restorePhotos(trash).then(
            () => {
              setToast(t('trash.restored', { count: trash.length }))
              reload()
            },
            () => setToast(t('library.notice.restoreFailed')),
          ),
      },
    })
  }

  const ready = visible.filter((g) => g.every((id) => photos.has(id)))
  let body
  if (failed) body = <LoadFailed message={t('duplicates.loadFailed')} onRetry={reload} />
  else if (!found) body = <Loading shape="cards" label={t('duplicates.loading')} />
  else if (found.groups.length === 0 && found.totalGroups <= 0) {
    body = (
      <div className="empty">
        <Icon name="photos" />
        <h2>{t('duplicates.emptyTitle')}</h2>
        <p>{t('duplicates.emptyBody', { count: found.compared })}</p>
      </div>
    )
  } else {
    body = (
      <>
        {ready.map((group) => (
          <SimilarGroup
            key={group.join()}
            photos={group.map((id) => photos.get(id)!)}
            onResolve={(keep, trash) => resolve(group, keep, trash)}
          />
        ))}
        {ready.length < visible.length && <Loading shape="cards" count={3} label={t('duplicates.loadingPhotos')} />}
        {found.groups.length > shown && (
          <Button onClick={() => setShown((n) => n + PAGE)}>{t('duplicates.more')}</Button>
        )}
        {found.groups.length === 0 && <Button onClick={reload}>{t('duplicates.more')}</Button>}
      </>
    )
  }

  return (
    <section className="content duplicates" ref={page}>
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1 tabIndex={-1}>{t('nav.duplicates')}</h1>
        </div>
      </div>
      <p className="duplicates__lead">{t('duplicates.lead')}</p>
      {found && !failed && (
        <p className="duplicates__count">
          {found.totalGroups > 0 && t('duplicates.count', { count: found.totalGroups, photos: found.totalPhotos })}
          {found.waiting > 0 && ` ${t('duplicates.waiting', { count: found.waiting })}`}
        </p>
      )}
      {body}
    </section>
  )
}
