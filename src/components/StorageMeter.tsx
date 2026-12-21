import { useTranslation } from 'react-i18next'
import { formatNumber } from '../i18n/format'
import type { UsagePart } from '../storage/usage'
import { formatBytes } from '../upload/format'

/**
 * What a library (or the whole server) stores: the total with a bar split into originals and previews and
 * thumbnails (the two add up to the total), the photo and video counts, and what the Trash holds, which is part of
 * the total until it is purged. The numbers are ciphertext bytes in the bucket, as the bucket bills them.
 */
export function StorageMeter({ part, libraries }: { part: UsagePart; libraries?: number }) {
  const { t } = useTranslation()
  const total = Math.max(part.totalBytes, 1)
  const share = (bytes: number) => `${Math.min(100, (bytes / total) * 100)}%`
  return (
    <div className="storage-meter">
      <p className="storage-meter__total">{t('storage.used', { bytes: formatBytes(part.totalBytes) })}</p>
      <div className="storage-meter__bar" aria-hidden="true">
        <i className="storage-meter__originals" style={{ width: share(part.originalBytes) }} />
        <i className="storage-meter__derivatives" style={{ width: share(part.derivativeBytes) }} />
      </div>
      <dl className="facts storage-meter__facts">
        <div>
          <dt>
            <span className="storage-meter__key storage-meter__key--originals" aria-hidden="true" />
            {t('storage.originals')}
          </dt>
          <dd>{formatBytes(part.originalBytes)}</dd>
        </div>
        <div>
          <dt>
            <span className="storage-meter__key storage-meter__key--derivatives" aria-hidden="true" />
            {t('storage.derivatives')}
          </dt>
          <dd>{formatBytes(part.derivativeBytes)}</dd>
        </div>
        <div>
          <dt>{t('storage.trash')}</dt>
          <dd>{t('storage.trashValue', { count: part.trashItems, bytes: formatBytes(part.trashBytes) })}</dd>
        </div>
        <div>
          <dt>{t('storage.photos')}</dt>
          <dd>{formatNumber(part.photos)}</dd>
        </div>
        <div>
          <dt>{t('storage.videos')}</dt>
          <dd>{formatNumber(part.videos)}</dd>
        </div>
        {libraries !== undefined && (
          <div>
            <dt>{t('storage.libraries')}</dt>
            <dd>{formatNumber(libraries)}</dd>
          </div>
        )}
      </dl>
      <p className="field-hint">{t('storage.note')}</p>
    </div>
  )
}
