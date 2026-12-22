import { useEffect, useId, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatList } from '../i18n/format'
import { createAnnouncer, type UploadNotice } from '../upload/announce'
import type { UploadError, UploadItemView, UploadSnapshot } from '../upload/engine'
import { useStorageText } from '../storage/storageText'
import { formatBytes, formatEta, formatSpeed } from '../upload/format'
import type { Processing } from '../upload/useProcessing'
import type { UploadActions } from '../upload/useUploads'
import { Button, IconButton } from '../ui/Button'
import { cx } from '../ui/cx'
import { Icon } from './Icon'
import { StorageAction } from './StorageNotice'

type PanelProps = {
  snapshot: UploadSnapshot
  notice: UploadNotice | null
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
      case 'rejected':
        return t('upload.error.rejected')
      default:
        return t('upload.error.unknown')
    }
  }
}

function UploadRow({ item, actions, thumbnail, stage }: { item: UploadItemView; actions: UploadActions; thumbnail: boolean; stage: Processing | undefined }) {
  const { t } = useTranslation()
  const errorText = useErrorText()
  const name = item.name
  const moving = item.state === 'queued' || item.state === 'hashing' || item.state === 'uploading' || item.state === 'finishing'
  const showBar = item.state !== 'failed' && item.state !== 'done' && item.state !== 'duplicate' && item.state !== 'interrupted'
  // Every byte is there and the server has not answered yet: it is putting the file away.
  const saving = item.state === 'finishing' || (item.state === 'uploading' && item.partsTotal > 0 && item.partsDone === item.partsTotal)
  const indeterminate = (item.state === 'hashing' || saving) && item.waiting === null

  let chip: string = t(`upload.status.${item.state}`)
  if (item.state === 'done' && stage) chip = t(`upload.status.${stage === 'failed' ? 'noPreview' : stage}`)
  else if (moving && item.waiting === 'storage') chip = t('upload.status.waitingStorage')
  else if (item.state === 'uploading' && item.waiting === 'network') chip = t('upload.status.waitingNetwork')
  else if (item.state === 'uploading' && item.waiting === 'server') chip = t('upload.status.waitingServer')
  else if (item.state === 'uploading' && item.waiting === 'retry') chip = t('upload.status.retrying')
  else if (saving) chip = t('upload.status.finishing')

  const detail: string[] = []
  if (item.state === 'uploading' && !item.waiting && !saving) {
    detail.push(t('upload.row.of', { done: formatBytes(item.bytesDone), total: formatBytes(item.size) }))
    if (item.speed > 0) detail.push(formatSpeed(item.speed))
    if (item.etaSeconds !== null) detail.push(formatEta(item.etaSeconds))
  } else if (item.state === 'paused' || item.state === 'queued') {
    detail.push(formatBytes(item.size))
  } else if (item.state === 'done' || item.state === 'duplicate' || item.state === 'interrupted') {
    detail.push(formatBytes(item.size))
  }

  const valueText = indeterminate
    ? chip
    : t('upload.row.valueText', { percent: item.percent, done: formatBytes(item.bytesDone), total: formatBytes(item.size) })

  return (
    <li className="upload-row" data-state={item.state} data-stage={item.state === 'done' ? stage : undefined}>
      <Thumbnail item={item} enabled={thumbnail} />
      <div className="upload-row__main">
        <p className="upload-row__name" title={item.relativePath ?? name}>
          {name}
        </p>
        <p className="upload-row__meta">
          <span className={cx('upload-status', `upload-status--${item.state}`, item.state === 'done' && stage && `is-${stage}`)}>
            {item.state === 'done' && stage === 'processing' && <span className="spinner" aria-hidden="true" />}
            {chip}
          </span>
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
}

/**
 * The upload list: bottom-right on desktop, a sheet above the tab bar on small screens, a compact pill when
 * collapsed. Nothing renders while there is nothing to show.
 */
export function UploadPanel({ snapshot, notice, actions, onDismissNotice, onSelectFiles, processing = NOTHING_PROCESSING }: PanelProps) {
  const { t } = useTranslation()
  const storageText = useStorageText()
  const bodyId = useId()
  const [collapsed, setCollapsed] = useState(false)
  const { items, summary } = snapshot
  const skipped = useMemo(() => notice?.skipped ?? [], [notice])
  const skippedText = useMemo(() => {
    const unsupported = skipped.filter((s) => s.reason === 'unsupported').length
    const empty = skipped.filter((s) => s.reason === 'empty').length
    return formatList([
      ...(unsupported ? [t('upload.skip.unsupported', { count: unsupported })] : []),
      ...(empty ? [t('upload.skip.empty', { count: empty })] : []),
    ])
  }, [skipped, t])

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
  else title = t('upload.head.skipped')

  const counts = [
    ...(summary.done ? [t('upload.counts.done', { count: summary.done })] : []),
    ...(summary.duplicate ? [t('upload.counts.duplicate', { count: summary.duplicate })] : []),
    ...(summary.failed ? [t('upload.counts.failed', { count: summary.failed })] : []),
  ]
  let subtitle = ''
  if (summary.offline) subtitle = t('upload.head.offline')
  else if (summary.busy && summary.speed > 0) {
    subtitle = formatList([formatSpeed(summary.speed), ...(summary.etaSeconds !== null ? [formatEta(summary.etaSeconds)] : []), ...counts])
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
          {skipped.length > 0 && (
            <div className="upload-notice">
              <p>
                {t('upload.notice.skipped', { count: skipped.length, reasons: skippedText })}
              </p>
              <details>
                <summary>{t('upload.notice.showNames')}</summary>
                <ul>
                  {skipped.slice(0, 50).map((s, i) => (
                    <li key={`${s.name}-${i}`}>{s.name}</li>
                  ))}
                  {skipped.length > 50 && <li>{t('upload.notice.more', { count: skipped.length - 50 })}</li>}
                </ul>
              </details>
              <Button variant="ghost" onClick={onDismissNotice}>
                {t('upload.notice.dismiss')}
              </Button>
            </div>
          )}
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
            <ul className="upload-list">
              {items.map((item, index) => (
                <UploadRow
                  key={item.id}
                  item={item}
                  actions={actions}
                  thumbnail={index < THUMBNAIL_ROWS}
                  stage={item.assetId ? processing.get(item.assetId) : undefined}
                />
              ))}
            </ul>
          )}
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
export function UploadAnnouncer({ snapshot, notice, processing = NOTHING_PROCESSING }: { snapshot: UploadSnapshot; notice: UploadNotice | null; processing?: ReadonlyMap<string, Processing> }) {
  const { t } = useTranslation()
  const [message, setMessage] = useState('')
  const announcer = useMemo(
    () => createAnnouncer((key, options) => String(t(key as never, options as never))),
    [t],
  )
  useEffect(() => {
    const preparing = [...processing.values()].filter((stage) => stage === 'processing').length
    const next = announcer(snapshot.summary, notice, preparing, processing.size - preparing)
    if (next) setMessage(next)
  }, [announcer, snapshot.summary, notice, processing])
  return (
    <div className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="upload-live">
      {message}
    </div>
  )
}
