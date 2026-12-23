import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { PhotoGrid } from '../components/PhotoGrid'
import { SelectionBar, type BarAction } from '../components/SelectionBar'
import { EmptyTrashConfirm, PurgeConfirm } from '../components/TrashDialogs'
import { Viewer } from '../components/Viewer'
import { ViewerWait } from '../components/ViewerWait'
import { useViewerParam } from '../hooks/useViewerParam'
import { SelectAllConfirm } from '../components/SelectAllConfirm'
import { useSelection, useSelectionShortcuts } from '../selection/useSelection'
import { useUsage } from '../storage/useUsage'
import type { LibraryQuery } from '../store/types'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { formatBytes } from '../upload/format'
import type { LibraryContext } from './LibraryPage'

const TRASH: LibraryQuery = { view: 'trash', album: null, query: '' }

type Confirm = { kind: 'purge'; ids: string[]; done?: () => void } | { kind: 'empty' } | null

/**
 * The Trash (OP-031): the same windowed grid, selection and viewer as the library, over the trash list. Tiles say how
 * many days are left; the selection bar and the viewer offer Restore and Delete forever (which asks first), and the
 * header can empty the whole trash. Restoring and deleting take photos out of the list at once; the change feed
 * confirms it.
 */
export function TrashPage(props: LibraryContext) {
  // The browser-only library has no trash: it removes photos for good, as in 0.1.0.
  if (props.store.mode !== 'server') return <NotFound />
  return <TrashView {...props} />
}

function TrashView({ store, setToast }: LibraryContext) {
  const { t } = useTranslation()
  const viewer = useViewerParam()
  const usage = useUsage()
  const [confirm, setConfirm] = useState<Confirm>(null)

  useEffect(() => store.open(TRASH), [store])
  useEffect(
    () =>
      store.onNotice((notice) => {
        setToast(t(`library.notice.${notice}`))
      }),
    [store, setToast, t],
  )

  const list = store.list(TRASH)
  const visible = list.photos
  const info = store.trashInfo()
  const total = list.total ?? visible.length
  const known = list.total !== null && !list.loading && !(list.error && visible.length === 0)
  const bytes = usage.usage?.library.trashBytes

  const active = viewer.openId ? store.photo(viewer.openId) : undefined
  const activeIndex = active ? visible.findIndex((p) => p.id === active.id) : -1
  const prev = activeIndex > 0 ? visible[activeIndex - 1] : undefined
  const next = activeIndex >= 0 ? visible[activeIndex + 1] : undefined
  useEffect(() => {
    if (viewer.openId && !active) store.requestPhoto(viewer.openId)
  }, [store, viewer.openId, active])
  const nearEnd = activeIndex >= 0 && activeIndex >= visible.length - 3
  useEffect(() => {
    if (nearEnd && list.hasMore) store.loadMore(TRASH)
  }, [store, nearEnd, list.hasMore])

  const order = useMemo(() => visible.map((p) => p.id), [visible])
  const selection = useSelection(order, 'trash')
  useSelectionShortcuts(selection, visible.length > 0 && !active && confirm === null)
  const selected = selection.ids

  function restore(ids: string[], done?: () => void) {
    done?.()
    store.restorePhotos(ids).then(
      () => setToast(t('trash.restored', { count: ids.length })),
      () => {}, // The store showed a notice.
    )
  }

  function purge(ids: string[], done?: () => void) {
    done?.()
    store.purgePhotos(ids).then(
      () => setToast(t('trash.purged', { count: ids.length })),
      () => {},
    )
  }

  const barActions: BarAction[] = [
    { id: 'restore', label: t('trash.restore'), icon: 'retry', onSelect: () => restore(selected, selection.clear) },
    {
      id: 'purge',
      label: t('trash.deleteForever'),
      icon: 'trash',
      danger: true,
      onSelect: () => setConfirm({ kind: 'purge', ids: selected, done: selection.clear }),
    },
  ]

  const empty = visible.length === 0 && !list.loading && !list.error && total === 0
  let body
  if (visible.length) {
    body = (
      <PhotoGrid
        photos={visible}
        label={t('nav.trash')}
        selection={selection}
        selecting={selected.length > 0}
        onOpen={(p) => viewer.open(p.id)}
        paging={{ hasMore: list.hasMore, onLoadMore: () => store.loadMore(TRASH) }}
      />
    )
  } else if (list.error) {
    body = (
      <LoadFailed message={t('trash.loadFailed')} onRetry={() => store.open(TRASH)} />
    )
  } else if (empty) {
    body = (
      <div className="empty">
        <Icon name="trash" />
        <h2>{t('trash.empty.title')}</h2>
        <p>{info.retentionDays ? t('trash.empty.bodyDays', { retentionDays: info.retentionDays }) : t('trash.empty.body')}</p>
      </div>
    )
  } else {
    body = (
      <Loading shape="grid" label={t('trash.loading')} />
    )
  }

  return (
    <section className="content">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1>{t('nav.trash')}</h1>
        </div>
      </div>
      <div className="trash-header">
        <div>
          <p className="trash-header__facts">
            {/* Not "0 items" before the answer is in; the line keeps its height. */}
            {known ? t('trash.count', { count: total }) : '\u00a0'}
            {known && bytes !== undefined && ` · ${t('trash.size', { bytes: formatBytes(bytes) })}`}
          </p>
          {info.retentionDays !== null && (
            <p className="trash-header__note">{t('trash.note', { retentionDays: info.retentionDays })}</p>
          )}
        </div>
        {known && total > 0 && (
          <Button variant="danger" onClick={() => setConfirm({ kind: 'empty' })}>
            <Icon name="trash" />
            {t('trash.emptyAction')}
          </Button>
        )}
      </div>
      <SelectionBar count={selected.length} actions={barActions} onClear={selection.clear} />
      <SelectAllConfirm selection={selection} />
      {body}
      {confirm?.kind === 'purge' && (
        <PurgeConfirm count={confirm.ids.length} onClose={() => setConfirm(null)} onConfirm={() => purge(confirm.ids, confirm.done)} />
      )}
      {confirm?.kind === 'empty' && (
        <EmptyTrashConfirm
          count={total}
          onClose={() => setConfirm(null)}
          onConfirm={() =>
            void store.emptyTrash().then(
              () => setToast(t('trash.emptied')),
              () => {},
            )
          }
        />
      )}
      {viewer.openId && !active && (
        <ViewerWait state={store.photoState(viewer.openId)} onRetry={() => store.requestPhoto(viewer.openId!)} onClose={viewer.close} />
      )}
      {active && (
        <Viewer
          photo={active}
          hasPrev={!!prev}
          hasNext={!!next}
          onPrev={() => prev && viewer.step(prev.id)}
          onNext={() => next && viewer.step(next.id)}
          onFirst={() => visible[0] && viewer.step(visible[0].id)}
          onLast={() => visible.length > 0 && viewer.step(visible[visible.length - 1]!.id)}
          position={activeIndex >= 0 ? { index: activeIndex, total } : undefined}
          onClose={viewer.close}
          onFavorite={() => {}}
          onShare={() => {}}
          onRemove={() => {}}
          inTrash={{
            onRestore: (p) => restore([p.id], viewer.close),
            onDelete: (p) => setConfirm({ kind: 'purge', ids: [p.id], done: viewer.close }),
          }}
        />
      )}
    </section>
  )
}
