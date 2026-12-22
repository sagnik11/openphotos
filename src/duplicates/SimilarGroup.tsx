import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { formatWallClock } from '../dates/format'
import { formatDate, formatList } from '../i18n/format'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { VisuallyHidden } from '../ui/VisuallyHidden'
import { formatBytes } from '../upload/format'
import { CompareDialog } from './CompareDialog'
import { suggestBest } from './review'

/** What tells two shots apart: when, how large, what it was saved as. */
export function Facts({ photo }: { photo: Photo }) {
  const { t } = useTranslation()
  const s = photo.server
  const taken = s?.takenAt.local
    ? formatWallClock(s.takenAt.local, { dateStyle: 'medium', timeStyle: 'medium' })
    : formatDate(photo.createdAt)
  const facts = [
    s?.width && s.height ? t('duplicates.dimensions', { width: s.width, height: s.height }) : '',
    s?.bytes ? formatBytes(s.bytes) : '',
    s?.pair || s?.isRaw ? t('duplicates.raw') : '',
  ].filter(Boolean)
  return (
    <span className="similar-facts">
      <b>{s?.fileName ?? photo.name}</b>
      <span>{taken}</span>
      <span>{formatList(facts)}</span>
    </span>
  )
}

export function KeepToggle({ photo, keep, onKeep }: { photo: Photo; keep: boolean; onKeep: (id: string, keep: boolean) => void }) {
  const { t } = useTranslation()
  return (
    <label className="similar-keep">
      <input type="checkbox" checked={keep} onChange={(e) => onKeep(photo.id, e.target.checked)} />
      <span>{t('duplicates.keep')}</span>{' '}
      <VisuallyHidden>{photo.server?.fileName ?? photo.name}</VisuallyHidden>
    </label>
  )
}

type Props = {
  photos: Photo[]
  /** Rejects when nothing was changed; the page says why. */
  onResolve: (keep: string[], trash: string[]) => Promise<void>
}

/** One group: what each photo is, which are kept, and the two decisions. Nothing moves before the confirmation. */
export function SimilarGroup({ photos, onResolve }: Props) {
  const { t } = useTranslation()
  const headingId = useId()
  const best = suggestBest(photos)
  /** Null until the user chose: the suggestion. */
  const [chosen, setChosen] = useState<ReadonlySet<string> | null>(null)
  const [comparing, setComparing] = useState<string | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)

  const keep = chosen ?? new Set(best ? [best.id] : [])
  const kept = photos.filter((p) => keep.has(p.id))
  const leaving = photos.filter((p) => !keep.has(p.id))
  const first = photos[0]

  function onKeep(id: string, on: boolean) {
    const next = new Set(keep)
    if (on) next.add(id)
    else next.delete(id)
    setChosen(next)
  }

  function decide(keepIds: Photo[], trashIds: Photo[]) {
    setBusy(true)
    onResolve(
      keepIds.map((p) => p.id),
      trashIds.map((p) => p.id),
    ).catch(() => setBusy(false))
  }

  if (!first || !best) return null
  return (
    <section className="similar-group" aria-labelledby={headingId}>
      <h2 id={headingId} tabIndex={-1}>
        {t('duplicates.group', { count: photos.length })}
        <span>
          {first.server?.takenAt.local
            ? formatWallClock(first.server.takenAt.local, { dateStyle: 'medium' })
            : formatDate(first.createdAt)}
        </span>
      </h2>
      <ul className="similar-photos">
        {photos.map((photo) => (
          <li key={photo.id} className={keep.has(photo.id) ? 'similar-photo is-kept' : 'similar-photo'}>
            <button
              type="button"
              className="similar-photo__open"
              aria-label={t('duplicates.compare', { name: photo.server?.fileName ?? photo.name })}
              onClick={() => setComparing(photo.id)}
            >
              <img src={photo.server?.thumbMediumUrl ?? photo.url} alt="" loading="lazy" draggable={false} />
            </button>
            {photo.id === best.id && <span className="similar-badge">{t('duplicates.suggested')}</span>}
            {photo.favorite && (
              <span className="similar-favorite">
                <Icon name="heart" />
                <VisuallyHidden>{t('action.favorite')}</VisuallyHidden>
              </span>
            )}
            <Facts photo={photo} />
            <KeepToggle photo={photo} keep={keep.has(photo.id)} onKeep={onKeep} />
          </li>
        ))}
      </ul>
      <div className="similar-actions">
        {kept.length > 0 && leaving.length > 0 && (
          <Button variant="primary" busy={busy} busyText={t('duplicates.working')} onClick={() => setConfirming(true)}>
            {t('duplicates.trashOthers', { keep: kept.length, count: leaving.length })}
          </Button>
        )}
        <Button busy={busy} onClick={() => decide(photos, [])}>
          {t('duplicates.keepAll')}
        </Button>
        {kept.length === 0 && <p>{t('duplicates.keepNone')}</p>}
      </div>
      {comparing !== null && (
        <CompareDialog
          photos={photos}
          leftId={comparing === best.id ? best.id : (kept.find((p) => p.id !== comparing) ?? best).id}
          rightId={comparing === best.id ? (photos.find((p) => p.id !== best.id) ?? best).id : comparing}
          keep={keep}
          onKeep={onKeep}
          onClose={() => setComparing(null)}
        />
      )}
      {confirming && (
        <Dialog open onClose={() => setConfirming(false)} labelledBy={`${headingId}-confirm`} className="album-dialog">
          <h2 id={`${headingId}-confirm`}>{t('trash.confirmTitle', { count: leaving.length })}</h2>
          <p>{t('duplicates.confirmBody', { keep: kept.length, count: leaving.length })}</p>
          {leaving.some((p) => p.server?.pair) && <p>{t('duplicates.confirmRaw')}</p>}
          <div className="dialog-actions">
            <Button variant="ghost" onClick={() => setConfirming(false)}>
              {t('action.cancel')}
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                setConfirming(false)
                decide(kept, leaving)
              }}
            >
              {t('trash.confirm')}
            </Button>
          </div>
        </Dialog>
      )}
    </section>
  )
}
