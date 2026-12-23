import { memo, useEffect, useId, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatList } from '../i18n/format'
import { createAnnouncer, type UploadNotice } from '../upload/announce'
import type { SkippedFile } from '../upload/files'
import type { UploadError, UploadItemView, UploadSnapshot } from '../upload/engine'
import { useStorageText } from '../storage/storageText'
import { formatBytes, formatEta, formatSpeed } from '../upload/format'
import { NONE_LEFT_OUT, tallyUploads, type LeftOut } from '../upload/tally'
import type { Processing } from '../upload/useProcessing'
import type { UploadActions } from '../upload/useUploads'
import { Button, IconButton } from '../ui/Button'
import { cx } from '../ui/cx'
import { Icon } from './Icon'
import { StorageAction } from './StorageNotice'
import { UploadList, UploadMatch, type MatchProps, type UploadLibrary } from './UploadList'

type PanelProps = {
  snapshot: UploadSnapshot
  notice: UploadNotice | null
  /** Chosen files that are not in the list, so that the numbers add up to what was chosen. */
  left?: LeftOut
  /** Knows the photos that files turned out to be the same as. It changes in place: draw the panel again when it does. */
  library?: UploadLibrary
  actions: UploadActions
  onDismissNotice: () => void
  /** Opens the file picker, for resuming interrupted uploads. */
  onSelectFiles: () => void
  /** What the server is doing with the uploaded files, by asset id (`useProcessing`). */
  processing?: ReadonlyMap<string, Processing>
}

const NOTHING_PROCESSING: ReadonlyMap<string, Processing> = new Map()

/** Rows past this many get no thumbnail: decoding hundreds of images for a progress list is not worth it. */
const THUMBNAIL_ROWS = 40
const THUMBNAIL_MAX_BYTES = 20 * 1024 * 1024
const THUMBNAIL_TYPES = new Set(['image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/avif'])

function Thumbnail({ item, enabled }: { item: UploadItemView; enabled: boolean }) {
  const { file } = item
  const [url, setUrl] = useState<string | null>(null)
  // A file the browser cannot show after all gets the icon, not a broken picture.
  const [broken, setBroken] = useState(false)
  const eligible = enabled && !!file && THUMBNAIL_TYPES.has(file.type) && file.size <= THUMBNAIL_MAX_BYTES
  useEffect(() => {
    if (!eligible || !file) return
    const objectUrl = URL.createObjectURL(file)
    setUrl(objectUrl)
    setBroken(false)
    return () => {
      URL.revokeObjectURL(objectUrl)
      setUrl(null)
    }
  }, [eligible, file])
  return (
    <span className="upload-thumb" aria-hidden="true">
      {url && !broken ? <img src={url} alt="" decoding="async" onError={() => setBroken(true)} /> : <Icon name={item.type.startsWith('video/') ? 'video' : 'photos'} />}
    </span>
  )
}

function useErrorText() {
  const { t } = useTranslation()
  return (error: UploadError): string => {
    switch (error.code) {
      case 'too-large':
        return error.maxBytes !== undefined
          ? t('upload.error.tooLargeLimit', { limit: formatBytes(error.maxBytes) })
          : t('upload.error.tooLarge')
      case 'network':
        return t('upload.error.network')
      case 'server':
        return t('upload.error.server')
      case 'starting':
        return t('upload.error.starting')
      case 'bucket':
        return t('upload.error.bucket')
      case 'bucket-refused':
        return t('upload.error.bucketRefused')
      case 'keys':
        return t('upload.error.keys')
      case 'auth':
        return t('upload.error.auth')
      case 'setup':
        return t('upload.error.setup')
      case 'unsupported':
        return t('upload.error.unsupported')
      case 'changed':
        return t('upload.error.changed')
      case 'expired':
        return t('upload.error.expired')
      case 'unreadable':
        return t('upload.error.unreadable')
      case 'rejected':
        return t('upload.error.rejected')
      default:
        return t('upload.error.unknown')
    }
  }
}

/** Files named at once; the rest of a long list is a click away. */
const NAMED = 5
const LISTED = 50

function SkippedNames({ files }: { files: SkippedFile[] }) {
  const { t } = useTranslation()
  const why = (file: SkippedFile) => {
    if (file.reason === 'empty') return t('upload.skip.empty')
    if (file.reason === 'unreadable') return t('upload.skip.unreadable')
    return file.type ? t('upload.skip.unsupported', { type: file.type }) : t('upload.skip.noType')
  }
  return (
    <ul>
      {files.map((file, i) => (
        <li key={`${file.name}-${i}`}>
          <strong>{file.name}</strong>: {why(file)}
        </li>
      ))}
    </ul>
  )
}

/** What of the last batch is not being uploaded: each file with its reason, and apart from them the camera's side files. */
function SkippedNotice({ skipped, onDismiss }: { skipped: SkippedFile[]; onDismiss: () => void }) {
  const { t } = useTranslation()
  const problems = skipped.filter((s) => s.reason !== 'side-file')
  const side = skipped.filter((s) => s.reason === 'side-file')
  const listed = problems.slice(NAMED, LISTED)
  return (
    <div className="upload-notice">
      {problems.length > 0 && (
        <>
          <p>{t('upload.notice.skipped', { count: problems.length })}</p>
          <SkippedNames files={problems.slice(0, NAMED)} />
          {listed.length > 0 && (
            <details>
              <summary>{t('upload.notice.more', { count: problems.length - NAMED })}</summary>
              <SkippedNames files={listed} />
              {problems.length > LISTED && <p>{t('upload.notice.andMore', { count: problems.length - LISTED })}</p>}
            </details>
          )}
          {problems.some((s) => s.reason !== 'unsupported') && <p className="upload-notice__hint">{t('upload.notice.copyFirst')}</p>}
        </>
      )}
      {side.length > 0 && (
        <p>{t('upload.notice.sideFiles', { count: side.length, types: formatList([...new Set(side.map((s) => s.type))].sort()) })}</p>
      )}
      <Button variant="ghost" onClick={onDismiss}>
        {t('upload.notice.dismiss')}
      </Button>
    </div>
  )
}

type RowProps = {
  item: UploadItemView
  actions: UploadActions
  thumbnail: boolean
  stage: Processing | undefined
  /** The file is the same as a photo that is there already: the one the match props are about. */
  match: boolean
  position?: number
  of?: number
} & MatchProps

/** Drawn again only when something about the file changed: the list hears of every step of every file. */
const UploadRow = memo(function UploadRow({ item, actions, thumbnail, stage, match, matchName, matchThumb, openId, position, of }: RowProps) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const name = item.name
  const moving = item.state === 'queued' || item.state === 'hashing' || item.state === 'uploading' || item.state === 'finishing'
  const showBar = item.state !== 'failed' && item.state !== 'done' && item.state !== 'duplicate' && item.state !== 'interrupted'
  // Every byte is there and the server has not answered yet: it is putting the file away.
  const saving = item.state === 'finishing' || (item.state === 'uploading' && item.partsTotal > 0 && item.partsDone === item.partsTotal)
  const indeterminate = (item.state === 'hashing' || saving) && (item.waiting === null || item.waiting === 'file')

  let chip: string = t(`upload.status.${item.state}`)
  if (item.state === 'done' && stage) chip = t(`upload.status.${stage === 'failed' ? 'noPreview' : stage}`)
  else if (item.restored) chip = t('upload.status.restored')
  else if (moving && item.waiting === 'storage') chip = t('upload.status.waitingStorage')
  else if (item.state === 'uploading' && item.waiting === 'network') chip = t('upload.status.waitingNetwork')
  else if (item.state === 'uploading' && item.waiting === 'server') chip = t('upload.status.waitingServer')
  else if (item.state === 'uploading' && item.waiting === 'retry') chip = t('upload.status.retrying')
  else if (item.waiting === 'file') chip = t('upload.status.waitingFile')
  else if (saving) chip = t('upload.status.finishing')

  const detail: string[] = []
  if (item.state === 'uploading' && !saving) {
    detail.push(t('upload.row.of', { done: formatBytes(item.bytesDone), total: formatBytes(item.size) }))
    if (item.speed > 0) detail.push(formatSpeed(item.speed))
    if (item.etaSeconds !== null) detail.push(formatEta(item.etaSeconds))
  } else if ((item.state === 'paused' || item.state === 'interrupted') && item.bytesDone > 0) {
    detail.push(t('upload.row.of', { done: formatBytes(item.bytesDone), total: formatBytes(item.size) }))
  } else if (item.state !== 'failed') {
    detail.push(formatBytes(item.size))
  }

  const valueText = indeterminate
    ? chip
    : t('upload.row.valueText', { percent: item.percent, done: formatBytes(item.bytesDone), total: formatBytes(item.size) })

  return (
    <li className="upload-row" data-state={item.state} data-stage={item.state === 'done' ? stage : undefined} aria-posinset={position} aria-setsize={of}>
      <Thumbnail item={item} enabled={thumbnail} />
      <div className="upload-row__main">
        <p className="upload-row__name" title={item.relativePath ?? name}>
          {name}
        </p>
        <p className="upload-row__meta">
          {match ? (
            <UploadMatch name={name} matchName={matchName} matchThumb={matchThumb} openId={openId} />
          ) : (
            <span className={cx('upload-status', `upload-status--${item.state}`, item.state === 'done' && stage && `is-${stage}`)}>
              {item.state === 'done' && stage === 'processing' && <span className="spinner" aria-hidden="true" />}
              {chip}
            </span>
          )}
          {detail.length > 0 && <span>{formatList(detail)}</span>}
        </p>
        {showBar && (
          <div
            className={cx('upload-bar', indeterminate && 'upload-bar--busy')}
            role="progressbar"
            aria-label={t('upload.row.progress', { name })}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={indeterminate ? undefined : item.percent}
            aria-valuetext={valueText}
          >
            <span style={{ inlineSize: `${indeterminate ? 100 : item.percent}%` }} />
          </div>
        )}
        {item.error && (
          <p className="upload-row__error">
            {errorText(item.error)}
            {item.error.code === 'rejected' && item.error.message ? ` (${item.error.message})` : ''}
          </p>
        )}
      </div>
      <div className="upload-row__actions">
        {moving && (
          <IconButton aria-label={t('upload.row.pause', { name })} onClick={() => actions.pause(item.id)}>
            <Icon name="pause" />
          </IconButton>
        )}
        {item.state === 'paused' && (
          <IconButton aria-label={t('upload.row.resume', { name })} onClick={() => actions.resume(item.id)}>
            <Icon name="play" />
          </IconButton>
        )}
        {item.state === 'failed' && item.error?.retryable && (
          <IconButton aria-label={t('upload.row.retry', { name })} onClick={() => actions.retry(item.id)}>
            <Icon name="retry" />
          </IconButton>
        )}
        {(moving || item.state === 'paused') && (
          <IconButton aria-label={t('upload.row.cancel', { name })} onClick={() => actions.cancel(item.id)}>
            <Icon name="close" />
          </IconButton>
        )}
        {(item.state === 'failed' || item.state === 'interrupted') && (
          <IconButton aria-label={t('upload.row.remove', { name })} onClick={() => actions.cancel(item.id)}>
            <Icon name="close" />
          </IconButton>
        )}
      </div>
    </li>
  )
})

/**
 * The upload list: bottom-right on desktop, a sheet above the tab bar on small screens, a compact pill when
 * collapsed. Nothing renders while there is nothing to show.
 */
export function UploadPanel({ snapshot, notice, left = NONE_LEFT_OUT, library, actions, onDismissNotice, onSelectFiles, processing = NOTHING_PROCESSING }: PanelProps) {
  const { t } = useTranslation()
  const storageText = useStorageText()
  const bodyId = useId()
  const [collapsed, setCollapsed] = useState(false)
  const { items, summary } = snapshot
  const skipped = useMemo(() => notice?.skipped ?? [], [notice])
  const problems = skipped.filter((s) => s.reason !== 'side-file').length

  // A new batch opens the panel again, so a user who collapsed it still sees what was skipped.
  useEffect(() => {
    if (notice) setCollapsed(false)
  }, [notice])

  if (items.length === 0 && skipped.length === 0) return null

  const live = summary.total - summary.failed - summary.interrupted
  const finished = summary.done + summary.duplicate
  const preparing = [...processing.values()].filter((stage) => stage === 'processing').length
  // Finished and failed files need no bucket, so the queue is only "waiting" while some are left to send.
  const blocked = summary.storage !== null && (summary.busy || summary.paused > 0) ? summary.storage : null
  let title: string
  if (blocked && summary.busy) title = t('upload.head.waitingStorage')
  else if (summary.busy) title = t('upload.head.active', { done: finished, total: live })
  else if (summary.paused > 0) title = t('upload.head.paused')
  else if (summary.interrupted > 0 && live === 0 && summary.failed === 0) title = t('upload.head.interrupted', { count: summary.interrupted })
  else if (summary.failed > 0) title = t('upload.head.doneErrors')
  else if (preparing > 0) title = t('upload.head.processing', { count: preparing })
  else if (items.length > 0) title = t('upload.head.done')
  else title = problems > 0 ? t('upload.head.notUploaded', { count: problems }) : t('upload.head.skipped')

  const tally = tallyUploads(items)
  const parts = (
    [
      ['done', tally.uploaded],
      ['restored', tally.restored],
      ['duplicate', tally.already],
      ['copies', tally.copies],
      ['failed', tally.failed],
      // When everything was skipped, the title says it already.
      ['skipped', items.length > 0 || left.removed > 0 ? left.skipped : 0],
      ['removed', left.removed],
    ] as const
  ).filter(([, count]) => count > 0)
  const counts = parts.map(([key, count]) => t(`upload.counts.${key}`, { count }))
  let subtitle = ''
  if (summary.offline) subtitle = t('upload.head.offline')
  else if (summary.busy && summary.speed > 0) {
    subtitle = formatList([formatSpeed(summary.speed), ...(summary.etaSeconds !== null ? [formatEta(summary.etaSeconds)] : []), ...counts])
  } else if (!summary.busy && summary.paused + summary.interrupted === 0 && parts.length > 1) {
    // A total only when every file is in one of the numbers.
    subtitle = t('upload.counts.total', { count: parts.reduce((sum, [, count]) => sum + count, 0), counts: formatList(counts) })
  } else subtitle = formatList(counts)

  const hasPaused = summary.paused > 0
  const barPercent = summary.percent
  const overallText = t('upload.progress.valueText', {
    percent: barPercent,
    done: formatBytes(summary.bytesDone),
    total: formatBytes(summary.bytesTotal),
  })
  const hasFinished = summary.done + summary.duplicate > 0
  const hasLive = summary.busy || hasPaused
  const showBar = live > 0

  return (
    <section className={cx('upload-panel', collapsed && 'upload-panel--collapsed')} aria-labelledby={`${bodyId}-title`}>
      <header className="upload-panel__head">
        <div className="upload-panel__heading">
          <h2 id={`${bodyId}-title`}>{title}</h2>
          {subtitle && <p>{subtitle}</p>}
        </div>
        <IconButton
          aria-label={collapsed ? t('upload.control.expand') : t('upload.control.collapse')}
          aria-expanded={!collapsed}
          aria-controls={collapsed ? undefined : bodyId}
          onClick={() => setCollapsed((c) => !c)}
        >
          <Icon name={collapsed ? 'chevron-up' : 'chevron-down'} />
        </IconButton>
      </header>
      {showBar && (
        <div
          className={cx('upload-bar', 'upload-bar--overall')}
          role="progressbar"
          aria-label={t('upload.progress.overall')}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={barPercent}
          aria-valuetext={overallText}
        >
          <span style={{ inlineSize: `${barPercent}%` }} />
        </div>
      )}
      {!collapsed && (
        <div className="upload-panel__body" id={bodyId}>
          {skipped.length > 0 && <SkippedNotice skipped={skipped} onDismiss={onDismissNotice} />}
          {blocked && (
            <div className="upload-notice upload-notice--storage">
              <p>
                {storageText(blocked).body} {t('upload.waitingStorage')}
              </p>
              <StorageAction problem={blocked} />
            </div>
          )}
          {summary.interrupted > 0 && (
            <div className="upload-notice upload-notice--resume">
              <p>{t('upload.interrupted.body', { count: summary.interrupted })}</p>
              <div className="upload-notice__actions">
                <Button variant="secondary" onClick={onSelectFiles}>
                  {t('upload.interrupted.select')}
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => items.filter((i) => i.state === 'interrupted').forEach((i) => actions.cancel(i.id))}
                >
                  {t('upload.interrupted.discard')}
                </Button>
              </div>
            </div>
          )}
          {(hasLive || hasFinished || summary.failed > 0) && (
            <div className="upload-toolbar">
              {hasLive &&
                (summary.busy ? (
                  <Button variant="ghost" onClick={actions.pauseAll}>
                    <Icon name="pause" />
                    {t('upload.control.pauseAll')}
                  </Button>
                ) : null)}
              {hasPaused && (
                <Button variant="ghost" onClick={actions.resumeAll}>
                  <Icon name="play" />
                  {t('upload.control.resumeAll')}
                </Button>
              )}
              {hasLive && (
                <Button variant="ghost" onClick={actions.cancelAll}>
                  {t('upload.control.cancelAll')}
                </Button>
              )}
              {hasFinished && (
                <Button variant="ghost" onClick={actions.clearFinished}>
                  {t('upload.control.clearFinished')}
                </Button>
              )}
            </div>
          )}
          {items.length > 0 && (
            <UploadList
              items={items}
              tally={tally}
              busy={summary.busy}
              library={library}
              row={(item, index, match) => (
                <UploadRow
                  key={item.id}
                  item={item}
                  actions={actions}
                  thumbnail={index < THUMBNAIL_ROWS}
                  stage={item.assetId ? processing.get(item.assetId) : undefined}
                  match={match !== null}
                  {...match}
                  position={index + 1}
                  of={items.length}
                />
              )}
            />
          )}
          {!summary.busy && tally.copies > 0 && <p className="upload-keepopen">{t('upload.copiesNote')}</p>}
          {summary.busy && !blocked && <p className="upload-keepopen">{t('upload.keepOpen')}</p>}
          {!summary.busy && preparing > 0 && <p className="upload-keepopen">{t('upload.processingNote')}</p>}
        </div>
      )}
    </section>
  )
}

/**
 * The polite live region for uploads. It stays mounted so assistive technology is already watching when text
 * arrives, and it speaks only at milestones (see `createAnnouncer`), never for every percent.
 */
export function UploadAnnouncer({
  snapshot,
  notice,
  left = NONE_LEFT_OUT,
  processing = NOTHING_PROCESSING,
}: Pick<PanelProps, 'snapshot' | 'notice' | 'left' | 'processing'>) {
  const { t } = useTranslation()
  const [message, setMessage] = useState('')
  const announcer = useMemo(
    () => createAnnouncer((key, options) => String(t(key as never, options as never))),
    [t],
  )
  useEffect(() => {
    const preparing = [...processing.values()].filter((stage) => stage === 'processing').length
    const next = announcer(snapshot.summary, notice, preparing, processing.size - preparing, { ...tallyUploads(snapshot.items), ...left })
    if (next) setMessage(next)
  }, [announcer, snapshot, notice, left, processing])
  return (
    <div className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="upload-live">
      {message}
    </div>
  )
}
