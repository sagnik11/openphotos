import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation } from 'react-router'
import { Icon } from '../components/Icon'
import { formatWallClock } from '../dates/format'
import { formatDate } from '../i18n/format'
import { formatPosition } from '../map/geo'
import { PlaceInfo } from '../places/PlaceInfo'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { formatBytes } from '../upload/format'
import type { AssetDetail } from './assetDetail'
import {
  dateSourceKind,
  extensionOf,
  formatAperture,
  formatCoordinates,
  formatFocal,
  formatOffset,
  formatShutter,
  megapixels,
} from './format'

type Props = {
  photo: Photo
  detail: AssetDetail | null
  /** The detail could not be fetched (offline, or an older server): show what the row has. */
  failed: boolean
  headingId: string
  onClose: () => void
  /** Before the facts. */
  lead?: ReactNode
  /**
   * The capture date's action: "Edit date" (date correction, OP-042) for the user's own photos, shown under the
   * date and its source.
   */
  dateAction?: ReactNode
  /** The location's action, "Set location" (OP-047), for the user's own photos: the row is then there without one too. */
  locationAction?: ReactNode
}

/** How close "Show on map" goes: the photo's neighbourhood. */
const PLACE_ZOOM = 12

function Row({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className={className ? `info-row ${className}` : 'info-row'}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

/**
 * The viewer's info panel (OP-039): a side panel on wide screens, a bottom sheet on small ones. Everything comes from
 * the asset detail (`GET /api/assets/{id}`), falling back to the listing row; a field the file did not record is
 * left out rather than shown empty.
 */
export function InfoPanel({ photo, detail, failed, headingId, onClose, lead, dateAction, locationAction }: Props) {
  const { t } = useTranslation()
  const { pathname } = useLocation()
  const media = photo.server
  const row = detail?.row
  const meta = detail?.metadata ?? null
  const fileName = detail?.fileName ?? media?.fileName ?? photo.name
  const takenAt = row?.takenAt ?? media?.takenAt
  const source = media ? dateSourceKind(takenAt?.source) : null
  const width = detail?.width ?? media?.width ?? null
  const height = detail?.height ?? media?.height ?? null
  const isRaw = detail?.isRaw ?? media?.isRaw ?? false
  const mime = detail?.mime ?? media?.mime ?? ''
  const camera = [meta?.cameraMake, meta?.cameraModel].filter(Boolean).join(' ')
  const favorite = row?.favorite ?? photo.favorite
  const foreign = media?.ownerName !== null && media?.ownerName !== undefined
  const at = meta && meta.latitude !== null && meta.longitude !== null && meta.latitude !== undefined ? { lat: meta.latitude, lon: meta.longitude } : null
  const edit = detail?.locationEdit
  // The map draws the user's own photos outside the trash, and on the map itself there is nowhere to go. Another
  // person's photo that comes with its location (OP-063) is on the map of the album it is seen in.
  const albumPath = /^\/(?:albums|shared)\/[^/]+/.exec(pathname)?.[0]
  const mapPath = pathname === '/trash' || pathname.endsWith('/map') ? null : foreign ? (albumPath ? `${albumPath}/map` : null) : '/map'

  return (
    <section className="lightbox-panel" aria-labelledby={headingId}>
      <div className="lightbox-panel__head">
        <h3 id={headingId}>{t('viewer.info.title')}</h3>
        <Button iconOnly variant="ghost" aria-label={t('viewer.info.close')} onClick={onClose}>
          <Icon name="close" />
        </Button>
      </div>
      {lead}
      <dl className="info-list">
        <Row label={t('viewer.info.file')}>
          <span className="info-file">{fileName}</span>
        </Row>
        <Row label={t('viewer.info.date')} className="info-row--date">
          <span>
            {takenAt?.local
              ? formatWallClock(takenAt.local, { dateStyle: 'full', timeStyle: 'short' })
              : formatDate(photo.createdAt, { dateStyle: 'full', timeStyle: 'short' })}
          </span>
          {source && (
            <span className={source === 'file' || source === 'upload' ? 'info-note info-note--warn' : 'info-note'}>
              {t(`viewer.info.source.${source}`)}
            </span>
          )}
          {source === 'user' && media?.takenAtOriginal?.local && (
            <span className="info-note">{t('dates.original', { date: formatWallClock(media.takenAtOriginal.local) })}</span>
          )}
          {media && takenAt && (
            <span className="info-note">
              {takenAt.tzOffsetMin !== null && takenAt.tzOffsetMin !== undefined
                ? t('viewer.info.timezone', { offset: formatOffset(takenAt.tzOffsetMin) })
                : t('viewer.info.timezoneUnknown')}
            </span>
          )}
          <span className="info-date-action" data-slot="edit-date">
            {dateAction}
          </span>
        </Row>
        {camera && <Row label={t('viewer.info.camera')}>{camera}</Row>}
        {meta?.lens && <Row label={t('viewer.info.lens')}>{meta.lens}</Row>}
        {meta?.focalLengthMm ? (
          <Row label={t('viewer.info.focalLength')}>
            {formatFocal(meta.focalLengthMm)}
            {meta.focalLength35mm && Math.round(meta.focalLength35mm) !== Math.round(meta.focalLengthMm) ? (
              <span className="info-note">{t('viewer.info.focal35', { focal: formatFocal(meta.focalLength35mm) })}</span>
            ) : null}
          </Row>
        ) : null}
        {meta?.fNumber ? <Row label={t('viewer.info.aperture')}>{formatAperture(meta.fNumber)}</Row> : null}
        {meta?.exposureTimeS ? <Row label={t('viewer.info.shutter')}>{formatShutter(meta.exposureTimeS)}</Row> : null}
        {meta?.iso ? <Row label={t('viewer.info.iso')}>{t('viewer.info.isoValue', { iso: meta.iso })}</Row> : null}
        {width && height ? (
          <Row label={t('viewer.info.dimensions')}>{t('viewer.info.dimensionsValue', { width, height, mp: megapixels(width, height) })}</Row>
        ) : null}
        {detail?.bytes ? <Row label={t('viewer.info.size')}>{formatBytes(detail.bytes)}</Row> : null}
        {media && (
          <Row label={t('viewer.info.type')}>
            {isRaw ? t('viewer.info.typeRaw', { ext: extensionOf(fileName) }) : mime}
            {media.pair && <span className="info-note">{t('viewer.info.pairedWith', { name: media.pair.fileName })}</span>}
          </Row>
        )}
        {/* With an action the row stays while the detail is fetched again, so the button keeps the focus. */}
        {(at || locationAction) && (
          <Row label={t('viewer.info.location')}>
            {at ? formatCoordinates(at.lat, at.lon) : edit ? t('viewer.info.locationRemoved') : detail && t('viewer.info.locationNone')}
            {at && edit && <span className="info-note">{t('viewer.info.locationByUser')}</span>}
            {edit?.original && (
              <span className="info-note">{t('viewer.info.locationOriginal', { position: formatCoordinates(edit.original.lat, edit.original.lon) })}</span>
            )}
            {at && mapPath && (
              <Link to={{ pathname: mapPath, search: new URLSearchParams(formatPosition({ ...at, zoom: PLACE_ZOOM })).toString() }}>
                {t('viewer.info.showOnMap')}
              </Link>
            )}
            {locationAction && <span className="info-date-action">{locationAction}</span>}
          </Row>
        )}
        {detail && <PlaceInfo place={detail.place} personal={detail.personalPlaces} own={!foreign} />}
        {!media && photo.album && <Row label={t('viewer.info.albums')}>{photo.album}</Row>}
        {detail?.albums && detail.albums.length > 0 && (
          <Row label={t('viewer.info.albums')}>
            <ul className="info-albums">
              {detail.albums.map((a) => (
                <li key={a.id}>
                  <Link to={`/albums/${encodeURIComponent(a.id)}`}>{a.name}</Link>
                </li>
              ))}
            </ul>
          </Row>
        )}
        {foreign && <Row label={t('viewer.info.addedBy')}>{media!.ownerName || t('viewer.info.someone')}</Row>}
        {!foreign && <Row label={t('viewer.info.favorite')}>{favorite ? t('viewer.info.yes') : t('viewer.info.no')}</Row>}
      </dl>
      {media && !detail && !failed && <p className="info-note">{t('viewer.info.loading')}</p>}
    </section>
  )
}
