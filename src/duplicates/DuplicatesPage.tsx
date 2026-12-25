import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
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
import { duplicatesApi, type Groups, type SimilarGroups } from './review'
import { SimilarGroup } from './SimilarGroup'
import './duplicates.css'

/** Groups of each kind shown at first, and added by "Show more". */
const PAGE = 10
/** The server is still reading what smart search knows: ask again after these. */
const NOT_READY_MS = [4_000, 8_000, 15_000, 30_000, 60_000]

type Kind = 'near' | 'shots'
const NONE: Groups = { groups: [], totalGroups: 0, totalPhotos: 0 }

/** The list with the groups of one kind changed. */
function withGroups(found: SimilarGroups, kind: Kind, change: (g: Groups) => Groups): SimilarGroups {
  if (kind === 'near') return { ...found, ...change(found) }
  return found.shots ? { ...found, shots: { ...found.shots, ...change(found.shots) } } : found
}

/**
 * Similar photos (OP-066, `/duplicates`): groups of the user's own photos that look alike. The nearly identical ones come
 * with a suggestion which one to keep; similar shots, which smart search finds, come without any choice made. The server
 * says only which ids belong together; the rows are fetched for the groups on the page. Nothing is removed but by a
 * confirmed decision about one group, and that goes to the Trash, with Undo.
 */
export function DuplicatesPage(props: LibraryContext) {
  if (props.store.mode !== 'server') return <NotFound />
  return <Review {...props} />
}

function Review({ store, setToast }: LibraryContext) {
  const { t } = useTranslation()
  const [found, setFound] = useState<SimilarGroups | null>(null)
  const [photos, setPhotos] = useState<ReadonlyMap<string, Photo>>(new Map())
  const [shown, setShown] = useState({ near: PAGE, shots: PAGE })
  const [failed, setFailed] = useState(false)
  /** Goes up to ask again. */
  const [round, setRound] = useState(0)
  /** Similar shots that came after the user began with the groups on the page, or did not come at all. */
  const [later, setLater] = useState<'ready' | 'late' | null>(null)
  const page = useRef<HTMLElement>(null)
  const begun = useRef(false)
  /** The place of the group that was just decided. Its buttons are gone, so the group that took its place gets the focus. */
  const decided = useRef<number | null>(null)
  useEffect(() => {
    if (decided.current === null) return
    const headings = page.current?.querySelectorAll<HTMLElement>('.similar-group > h3')
    ;(headings?.[Math.min(decided.current, headings.length - 1)] ?? page.current?.querySelector('h1'))?.focus()
    decided.current = null
  }, [found])

  const reload = useCallback(() => {
    setFailed(false)
    setFound(null)
    setLater(null)
    setPhotos(new Map())
    setRound((n) => n + 1)
  }, [])

  useEffect(() => {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let tries = 0
    begun.current = false
    const again = () => {
      const wait = NOT_READY_MS[tries++]
      if (wait) timer = setTimeout(ask, wait)
      else setLater('late')
    }
    function ask() {
      const first = tries === 0
      duplicatesApi.list(abort.signal).then(
        (list) => {
          const loading = list.shots?.state === 'loading'
          // A group must not change under the hands of someone who is choosing in it.
          if (first || !begun.current) setFound(list)
          else if (!loading) return setLater('ready')
          if (loading) again()
        },
        () => {
          if (abort.signal.aborted) return
          if (first) setFailed(true)
          else again()
        },
      )
    }
    ask()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [round])

  const visible = {
    near: found?.groups.slice(0, shown.near) ?? [],
    shots: found?.shots?.groups.slice(0, shown.shots) ?? [],
  }
  // The first group on the page whose rows were not asked for yet starts the next request.
  const wanted = [...visible.near, ...visible.shots].flat().filter((id) => !photos.has(id)).join()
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
          const left = (g: Groups) => ({ ...g, groups: g.groups.map((ids) => ids.filter((id) => !gone.has(id))).filter((ids) => ids.length > 1) })
          setFound((now) => now && withGroups(withGroups(now, 'near', left), 'shots', left))
        }
      },
      () => current && setFailed(true),
    )
    return () => {
      current = false
    }
  }, [wanted, failed])

  const ready = (kind: Kind) => visible[kind].filter((g) => g.every((id) => photos.has(id)))

  async function resolve(kind: Kind, group: string[], keep: string[], trash: string[]) {
    try {
      await duplicatesApi.resolve(keep, trash)
    } catch (error) {
      if (isApiError(error) && error.code === 'keep_gone') {
        setToast(t('duplicates.changed'))
        reload()
      } else setToast(t('duplicates.resolveFailed'))
      throw error
    }
    decided.current = [...ready('near'), ...ready('shots')].indexOf(group)
    setFound(
      (now) =>
        now &&
        withGroups(now, kind, (g) => ({
          groups: g.groups.filter((one) => one !== group),
          totalGroups: g.totalGroups - 1,
          totalPhotos: g.totalPhotos - group.length,
        })),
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

  function section(kind: Kind) {
    const { groups, totalGroups } = kind === 'near' ? found! : (found!.shots ?? NONE)
    if (groups.length === 0 && totalGroups <= 0) return null
    const shownReady = ready(kind)
    return (
      <section className="duplicates__kind" aria-labelledby={`duplicates-${kind}`}>
        <h2 id={`duplicates-${kind}`} tabIndex={-1}>
          {kind === 'near' ? t('duplicates.nearTitle') : t('duplicates.shotsTitle')}
        </h2>
        <p>{kind === 'near' ? t('duplicates.nearLead') : t('duplicates.shotsLead')}</p>
        {shownReady.map((group) => (
          <SimilarGroup
            key={group.join()}
            kind={kind}
            photos={group.map((id) => photos.get(id)!)}
            onResolve={(keep, trash) => resolve(kind, group, keep, trash)}
          />
        ))}
        {shownReady.length < visible[kind].length && <Loading shape="cards" count={3} label={t('duplicates.loadingPhotos')} />}
        {groups.length > shown[kind] && (
          <Button onClick={() => setShown((n) => ({ ...n, [kind]: n[kind] + PAGE }))}>{t('duplicates.more')}</Button>
        )}
        {groups.length === 0 && <Button onClick={reload}>{t('duplicates.more')}</Button>}
      </section>
    )
  }

  const shots = found?.shots
  const nothing = !!found && [found, shots ?? NONE].every((g) => g.groups.length === 0 && g.totalGroups <= 0)
  let body: ReactNode
  if (failed) body = <LoadFailed message={t('duplicates.loadFailed')} onRetry={reload} />
  else if (!found) body = <Loading shape="cards" label={t('duplicates.loading')} />
  else if (nothing && shots?.state !== 'loading') {
    body = (
      <div className="empty">
        <Icon name="photos" />
        <h2>{t('duplicates.emptyTitle')}</h2>
        <p>{t('duplicates.emptyBody', { count: found.compared })}</p>
      </div>
    )
  } else {
    body = (
      <div onClickCapture={() => (begun.current = true)}>
        {section('near')}
        {section('shots')}
      </div>
    )
  }

  function goToShots() {
    const heading = document.getElementById('duplicates-shots')
    heading?.focus({ preventScroll: true })
    heading?.scrollIntoView({ block: 'start' })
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
        <>
          <p className="duplicates__count">
            {found.totalGroups > 0 && t('duplicates.count', { count: found.totalGroups, photos: found.totalPhotos })}
            {shots && shots.totalGroups > 0 && ` ${t('duplicates.shotsCount', { count: shots.totalGroups, photos: shots.totalPhotos })}`}
            {found.waiting > 0 && ` ${t('duplicates.waiting', { count: found.waiting })}`}
            {shots?.state === 'ready' && shots.unseen > 0 && ` ${t('duplicates.shotsUnseen', { count: shots.unseen })}`}
          </p>
          {shots?.state === 'loading' && (
            <div className="duplicates__shots" role="status">
              {later === null && <span className="spinner" aria-hidden="true" />}
              <span>
                {later === 'ready' ? t('duplicates.shotsReady') : later === 'late' ? t('duplicates.shotsLate') : t('duplicates.shotsLoading')}
              </span>
              {later && <Button onClick={reload}>{later === 'ready' ? t('duplicates.shotsShow') : t('error.retry')}</Button>}
            </div>
          )}
          {found.totalGroups > 0 && shots && shots.totalGroups > 0 && (
            <div className="duplicates__shots">
              <Button onClick={goToShots}>{t('duplicates.shotsGo')}</Button>
            </div>
          )}
        </>
      )}
      {body}
    </section>
  )
}
