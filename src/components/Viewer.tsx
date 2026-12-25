import { lazy, Suspense, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { formatDate, formatNumber } from '../i18n/format'
import { downloadsOf, type DownloadKind } from '../download'
import { matchCommand } from '../keys/shortcuts'
import type { Photo, ServerMedia } from '../types'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Dialog } from '../ui/Dialog'
import { SegmentedControl } from '../ui/SegmentedControl'
import { peopleWork, textWorks, useMl } from '../ml/state'
import { mediaOf, useAssetDetail, type AssetDetail } from '../viewer/assetDetail'
import { InfoPanel } from '../viewer/InfoPanel'
import { togglePlay } from '../viewer/videoKeys'
import { VideoView } from '../viewer/VideoView'
import type { SwipeDirection, ZoomControls } from '../viewer/ZoomStage'
import { Icon } from './Icon'

// The zoom and deep-zoom code loads with the first viewer, not with the grid.
const ZoomStage = lazy(() => import('../viewer/ZoomStage'))
// Who is in the photo, where the server knows.
const PhotoPeople = lazy(() => import('../people/PhotoPeople'))
const PhotoTags = lazy(() => import('../tags/PhotoTags'))
const PhotoText = lazy(() => import('../ml/PhotoText'))
const FaceBoxes = lazy(() => import('../people/FaceBoxes'))

type Props = {
  photo: Photo
  /** Navigation is bounded: there is no wraparound, so the buttons disable at the ends. */
  hasPrev: boolean
  hasNext: boolean
  onPrev: () => void
  onNext: () => void
  onFirst: () => void
  onLast: () => void
  onClose: () => void
  /** Where the photo is in the order being stepped through (0-based), for "3 / 214" and screen readers. */
  position?: { index: number; total: number }
  /** Absent for photos the user cannot favorite (someone else's, in an album shared with them). */
  onFavorite?: (id: string) => void
  onShare: (photo: Photo) => void
  /**
   * Downloads one of another person's files: the server may refuse it (its location cannot be removed), which a plain
   * link could not explain. Absent: a plain link.
   */
  onDownload?: (url: string) => void
  /** Server library, the user's own photos: opens the "Edit date" dialog (OP-042). */
  onEditDate?: (photo: Photo) => void
  /** Opens "Set location" (OP-047) for this photo; leave out where the user cannot. Also the L key. */
  onSetLocation?: (photo: Photo) => void
  /** Absent for photos the user cannot remove (someone else's). */
  onRemove?: (ids: string[]) => void
  /** The Delete key, where it differs from the button (it always asks first). */
  onRemoveKey?: (ids: string[]) => void
  /** Open the info panel, whatever it was last time ("I" on a tile). */
  showInfo?: boolean
  /** The server library: "Move to Trash" (it asks first) instead of the browser-only library's "Remove". */
  trash?: boolean
  /** Server library: opens the album picker for this photo. */
  onAddToAlbum?: (photo: Photo) => void
  /** Inside an album: makes this photo its cover. */
  onSetCover?: (photo: Photo) => void
  /** Photos can be found by what is in them: shows those that look like this one. */
  onFindSimilar?: (photo: Photo) => void
  /** The Trash: the viewer is read-only and offers Restore and Delete forever instead of the usual actions. */
  inTrash?: { onRestore: (photo: Photo) => void; onDelete: (photo: Photo) => void }
}

const INFO_KEY = 'openphotos.viewer.info'
/** Wide enough for the photo and the side panel together: the panel starts open there (04 section 3.5). */
const WIDE = '(min-width: 75rem)'

function initialInfo(): boolean {
  try {
    const saved = localStorage.getItem(INFO_KEY)
    if (saved !== null) return saved === '1'
  } catch {
    // Storage blocked: fall back to the screen width.
  }
  return typeof matchMedia === 'function' && matchMedia(WIDE).matches
}

/** A download button's name: "Download original", or for a RAW+JPEG pair the type of each file. */
function DownloadLabel({ kind }: { kind: DownloadKind }) {
  const { t } = useTranslation()
  if (kind === 'raw') return t('viewer.downloadRaw')
  if (kind === 'jpeg') return t('viewer.downloadJpeg')
  if (kind === 'heif') return t('viewer.downloadHeif')
  return t('viewer.downloadOriginal')
}

/** What the picture in front of the user is, for a RAW: the camera's own JPEG or the server's development. */
function viewingKey(source: string | null | undefined): 'embedded' | 'developed' | null {
  if (source === 'embedded') return 'embedded'
  if (source === 'demosaic') return 'developed'
  return null
}

type Shown = {
  key: string
  sources: string[]
  size: { width: number; height: number } | null
  tilesUrl: string | null
  isRaw: boolean
  previewSource: string | null
}

/** The picture of a server photo: its own preview, or for a pair with the toggle on, the other file's. */
function shownMedia(photo: Photo, media: ServerMedia, detail: AssetDetail | null, pair: AssetDetail | null, other: boolean): Shown {
  if (other && pair) {
    const m = mediaOf(pair)
    return {
      key: `${pair.id}:${m.previewUrl}`,
      sources: [m.previewUrl, m.thumbUrl].filter((s): s is string => !!s),
      size: pair.width && pair.height ? { width: pair.width, height: pair.height } : null,
      tilesUrl: m.tilesUrl,
      isRaw: pair.isRaw,
      previewSource: pair.previewSource,
    }
  }
  // Never the original: a 60 MP RAW or a 100 MB TIFF is not fetched just to look at it. Deep zoom has the full
  // resolution, tile by tile.
  const sources = [media.previewUrl, media.thumbMediumUrl, media.thumbUrl].filter((s): s is string => !!s)
  return {
    key: `${photo.id}:${sources.join(' ')}:${media.tilesUrl ?? ''}`,
    sources,
    size: media.width && media.height ? { width: media.width, height: media.height } : null,
    tilesUrl: media.tilesUrl,
    isRaw: media.isRaw,
    previewSource: detail?.previewSource ?? null,
  }
}

/** Shown while the zoom code loads: the same picture, not yet zoomable. */
function StaticPicture({ src, alt }: { src: string; alt: string }) {
  return (
    <div className="lightbox-media">
      <img src={src} alt={alt} decoding="async" />
    </div>
  )
}

/**
 * The photo viewer (OP-006, OP-039): a modal dialog over the current view. Photos zoom and pan (deep-zoom tiles for
 * large ones), videos play with the native controls, RAW files say which picture is shown and a RAW+JPEG pair can
 * switch between its two files, and the info panel lists what is known about the file. Left and right step through
 * the view's order, `i` toggles the panel, `f` fullscreen, `+`/`-`/`0`/`1` zoom.
 */
export function Viewer({
  photo,
  hasPrev,
  hasNext,
  onPrev,
  onNext,
  onFirst,
  onLast,
  onClose,
  position,
  onFavorite,
  onShare,
  onDownload,
  onEditDate,
  onSetLocation,
  onRemove,
  onRemoveKey,
  showInfo = false,
  trash = false,
  onAddToAlbum,
  onSetCover,
  onFindSimilar,
  inTrash,
}: Props) {
  const { t } = useTranslation()
  const infoHeading = useId()
  const shellRef = useRef<HTMLDivElement>(null)
  const zoomRef = useRef<ZoomControls>(null)
  const videoRef = useRef<HTMLVideoElement>(null)
  const [infoOpen, setInfoOpen] = useState(() => showInfo || initialInfo())
  const [fullscreen, setFullscreen] = useState(false)
  // The pair toggle and the deep-zoom source belong to one photo: stepping resets them.
  const [other, setOther] = useState<{ id: string; on: boolean }>({ id: photo.id, on: false })
  const [manifestSource, setManifestSource] = useState<{ key: string; source: string } | null>(null)
  const media = photo.server
  const { detail, failed } = useAssetDetail(media ? photo.id : null, media?.rev)
  const { detail: pairDetail } = useAssetDetail(media?.pair?.id ?? null, undefined)
  const pairPreview = pairDetail ? mediaOf(pairDetail).previewUrl : null
  const canToggle = !!media?.pair && !!media.previewUrl && !!pairPreview && media.kind === 'photo'
  const showOther = canToggle && other.id === photo.id && other.on
  const shown = media && media.kind === 'photo' ? shownMedia(photo, media, detail, pairDetail, showOther) : null
  // Who is in the user's own photos. Boxes only where they fit: over the photo itself, not the other file of a pair.
  const ml = useMl()
  const own = media !== undefined && media.ownerName === null && !inTrash
  const people = peopleWork(ml) && own
  const texts = textWorks(ml) && own && media.kind === 'photo'
  const [showFaces, setShowFaces] = useState(false)
  const boxes = people && showFaces && !showOther
  const viewing = shown?.isRaw ? viewingKey(manifestSource?.key === shown.key ? manifestSource.source : shown.previewSource) : null
  const rawBadge = media ? media.isRaw || !!media.pair?.isRaw : false

  // Screen readers hear where they are after each step (the dialog's name is read on open). Only a new photo is
  // announced, not a changed count.
  const [announced, setAnnounced] = useState({ id: photo.id, text: '' })
  if (announced.id !== photo.id) {
    setAnnounced({
      id: photo.id,
      text: position ? t('viewer.announce', { name: photo.name, position: position.index + 1, total: position.total }) : photo.name,
    })
  }

  useEffect(() => {
    const shell = shellRef.current
    const sync = () => setFullscreen(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', sync)
    return () => {
      document.removeEventListener('fullscreenchange', sync)
      if (document.fullscreenElement && shell?.contains(document.fullscreenElement)) void document.exitFullscreen?.().catch(() => {})
    }
  }, [])

  function toggleInfo() {
    setInfoOpen((open) => {
      try {
        localStorage.setItem(INFO_KEY, open ? '0' : '1')
      } catch {
        // Not remembered; still toggles.
      }
      return !open
    })
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) void document.exitFullscreen?.().catch(() => {})
    else void shellRef.current?.requestFullscreen?.().catch(() => {})
  }

  function onSwipe(direction: SwipeDirection) {
    if (direction === 'close') onClose()
    else if (direction === 'prev' && hasPrev) onPrev()
    else if (direction === 'next' && hasNext) onNext()
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.defaultPrevented) return
    const target = e.target as HTMLElement
    // Keys belong to the video while it has focus (it handles its own), and to text fields and radio groups.
    if (target instanceof HTMLVideoElement && e.key !== 'Escape') return
    if (target.closest('input, textarea, select, [contenteditable="true"]')) return
    if (target.closest('[role="radiogroup"]') && e.key.startsWith('Arrow')) return
    const onControl = !!target.closest('button, a')
    const zoom = zoomRef.current
    const video = videoRef.current
    const pan = (dx: number, dy: number) => zoom?.pan(dx, dy) ?? false
    const step = 96
    const command = matchCommand(e, [
      'viewerClose', 'pan', 'viewerStep', 'viewerEnds', 'viewerFavorite', 'viewerAddToAlbum', 'viewerTrash', 'viewerShare',
      'viewerDownload', 'zoomIn', 'zoomOut', 'zoomFit', 'zoomActual', 'viewerInfo', 'viewerSetLocation', 'fullscreen', 'playPause', 'mute',
    ])
    let handled = true
    switch (command) {
      case 'viewerClose':
        onClose()
        break
      // Shift with an arrow pans a zoomed picture; at fit, left and right step as without it.
      case 'pan':
        if (e.key === 'ArrowUp') handled = pan(0, step)
        else if (e.key === 'ArrowDown') handled = pan(0, -step)
        else if (!pan(e.key === 'ArrowLeft' ? step : -step, 0)) (e.key === 'ArrowLeft' ? onPrev : onNext)()
        break
      case 'viewerStep':
        if (e.key === 'ArrowLeft') onPrev()
        else onNext()
        break
      case 'viewerEnds':
        if (e.key === 'Home') onFirst()
        else onLast()
        break
      case 'viewerFavorite':
        if (onFavorite && !inTrash) onFavorite(photo.id)
        else handled = false
        break
      case 'viewerAddToAlbum':
        if (onAddToAlbum && !inTrash) onAddToAlbum(photo)
        else handled = false
        break
      case 'viewerTrash': {
        const remove = onRemoveKey ?? onRemove
        if (remove && !inTrash) remove([photo.id])
        else handled = false
        break
      }
      case 'viewerShare':
        if (inTrash) handled = false
        else onShare(photo)
        break
      case 'viewerDownload': {
        const link = shellRef.current?.querySelector<HTMLAnchorElement>('.lightbox-actions a[download]')
        if (link) link.click()
        else handled = false
        break
      }
      case 'zoomIn':
        if (zoom) zoom.zoomIn()
        else handled = false
        break
      case 'zoomOut':
        if (zoom) zoom.zoomOut()
        else handled = false
        break
      case 'zoomFit':
        if (zoom) zoom.fit()
        else handled = false
        break
      case 'zoomActual':
        if (zoom) zoom.actual()
        else handled = false
        break
      case 'viewerInfo':
        toggleInfo()
        break
      case 'viewerSetLocation':
        if (onSetLocation) onSetLocation(photo)
        else handled = false
        break
      case 'fullscreen':
        toggleFullscreen()
        break
      case 'playPause':
        if (video && !(onControl && e.key === ' ')) togglePlay(video)
        else handled = false
        break
      case 'mute':
        if (video) video.muted = !video.muted
        else handled = false
        break
      default:
        handled = false
    }
    if (handled) e.preventDefault()
  }

  let stage: ReactNode
  if (media?.kind === 'video') {
    stage = <VideoView key={[photo.id, media.videoUrl].join(' ')} photo={photo} media={media} videoRef={videoRef} />
  } else {
    const sources = shown ? shown.sources : [photo.url]
    const pending = media?.status === 'pending'
    const backdrop = media?.placeholder ? { backgroundImage: `url("${media.placeholder}")` } : undefined
    stage =
      sources.length === 0 ? (
        <div className="lightbox-media lightbox-state" style={backdrop}>
          <p className="lightbox-message" role="status">
            {pending && <span className="spinner" aria-hidden="true" />}
            {pending ? t('viewer.processing') : t('viewer.noPreview')}
          </p>
        </div>
      ) : (
        <Suspense fallback={<StaticPicture src={sources[0]!} alt={photo.name} />}>
          <ZoomStage
            // A new photo, or a preview made while the viewer is open, starts a new stage.
            key={shown?.key ?? `${photo.id}:${photo.url}`}
            controls={zoomRef}
            sources={sources}
            alt={photo.name}
            size={shown?.size ?? null}
            placeholder={media?.placeholder ?? null}
            tilesUrl={shown?.tilesUrl ?? null}
            onManifest={(m) => shown && setManifestSource({ key: shown.key, source: m.source })}
            onSwipe={onSwipe}
            overlay={
              boxes && (
                <Suspense fallback={null}>
                  <FaceBoxes assetId={photo.id} />
                </Suspense>
              )
            }
          />
        </Suspense>
      )
  }

  const pairOptions = media?.pair
    ? [
        { value: 'self', label: media.isRaw ? t('viewer.raw.raw') : t('viewer.raw.jpeg') },
        { value: 'other', label: media.pair.isRaw ? t('viewer.raw.raw') : t('viewer.raw.jpeg') },
      ]
    : []

  return (
    <Dialog open surface="none" className="lightbox" label={photo.name} onClose={onClose} onKeyDown={onKeyDown}>
      <div ref={shellRef} className={cx('lightbox-shell', infoOpen && 'lightbox-shell--info')}>
        <header className="lightbox-bar">
          <Button iconOnly variant="ghost" className="lightbox-close" aria-label={t('viewer.close')} onClick={onClose}>
            <Icon name="close" />
          </Button>
          <div className="lightbox-title">
            <h2>{photo.name}</h2>
            {photo.server ? (
              <p>
                {formatDate(photo.createdAt, photo.server.takenAt.local ? { dateStyle: 'medium', timeStyle: 'short' } : undefined)}
                {photo.server.takenAt.source === 'user' && ` · ${t('viewer.dateEdited')}`}
                {photo.server.ownerName && ` · ${t('viewer.addedBy', { name: photo.server.ownerName })}`}
                {photo.server.trash && ` · ${t('trash.daysLeft', { count: photo.server.trash.daysRemaining })}`}
              </p>
            ) : (
              <p>{t('viewer.meta', { album: photo.album, date: formatDate(photo.createdAt) })}</p>
            )}
          </div>
          {position && (
            <span className="lightbox-count" aria-hidden="true">
              {formatNumber(position.index + 1)} / {formatNumber(position.total)}
            </span>
          )}
          <div className="lightbox-actions">
            {inTrash ? (
              <>
                <Button onClick={() => inTrash.onRestore(photo)}>
                  <Icon name="retry" />
                  <span className="lightbox-label">{t('trash.restore')}</span>
                </Button>
                <Button onClick={() => inTrash.onDelete(photo)} className="lightbox-danger">
                  <Icon name="trash" />
                  <span className="lightbox-label">{t('trash.deleteForever')}</span>
                </Button>
              </>
            ) : (
              <>
                {onFavorite && (
                  <Button className="lightbox-fav" aria-pressed={photo.favorite} onClick={() => onFavorite(photo.id)}>
                    <Icon name="heart" />
                    <span className="lightbox-label">{t('action.favorite')}</span>
                  </Button>
                )}
                {/* Links, not buttons: the server sends the file as an attachment (Content-Disposition). */}
                {photo.server &&
                  downloadsOf(photo.server).map((d) => (
                    <a
                      key={d.url}
                      className="btn btn--secondary"
                      href={d.url}
                      download
                      onClick={(e) => {
                        if (!onDownload || photo.server?.ownerName === null) return
                        e.preventDefault()
                        onDownload(d.url)
                      }}
                    >
                      <Icon name="download" />
                      <span className="lightbox-label">
                        <DownloadLabel kind={d.kind} />
                      </span>
                    </a>
                  ))}
                {onAddToAlbum && (
                  <Button onClick={() => onAddToAlbum(photo)}>
                    <Icon name="album" />
                    <span className="lightbox-label">{t('selection.addToAlbum')}</span>
                  </Button>
                )}
                {onSetCover && (
                  <Button onClick={() => onSetCover(photo)}>
                    <Icon name="star" />
                    <span className="lightbox-label">{t('albums.setCover')}</span>
                  </Button>
                )}
                {/* On small screens it is in the info panel: the bar has no room left. */}
                {onFindSimilar && (
                  <Button className="lightbox-similar" onClick={() => onFindSimilar(photo)}>
                    <Icon name="similar" />
                    <span className="lightbox-label">{t('viewer.moreLikeThis')}</span>
                  </Button>
                )}
                <Button onClick={() => onShare(photo)}>
                  <Icon name="share" />
                  <span className="lightbox-label">{t('action.share')}</span>
                </Button>
                {onRemove && (
                  <Button onClick={() => onRemove([photo.id])} className="lightbox-danger">
                    <Icon name="trash" />
                    <span className="lightbox-label">{trash ? t('trash.move') : t('action.remove')}</span>
                  </Button>
                )}
              </>
            )}
            <Button iconOnly aria-label={t('viewer.info.toggle')} aria-pressed={infoOpen} aria-keyshortcuts="I" onClick={toggleInfo}>
              <Icon name="info" />
            </Button>
            <Button iconOnly aria-label={t('viewer.fullscreen')} aria-pressed={fullscreen} aria-keyshortcuts="F" onClick={toggleFullscreen}>
              <Icon name="fullscreen" />
            </Button>
          </div>
        </header>
        <div className="lightbox-body">
          <div className="lightbox-stage">
            {stage}
            {(rawBadge || canToggle) && (
              <div className="lightbox-raw">
                {rawBadge && <span className="lightbox-badge">{t('viewer.raw.badge')}</span>}
                {viewing && <span className="lightbox-viewing">{t(`viewer.raw.viewing.${viewing}`)}</span>}
                {canToggle && (
                  <SegmentedControl
                    aria-label={t('viewer.raw.toggle')}
                    options={pairOptions}
                    value={showOther ? 'other' : 'self'}
                    onChange={(v) => setOther({ id: photo.id, on: v === 'other' })}
                  />
                )}
              </div>
            )}
            <Button
              iconOnly
              variant="ghost"
              className="lightbox-nav lightbox-nav--prev"
              aria-label={t('viewer.previous')}
              aria-disabled={!hasPrev}
              onClick={() => hasPrev && onPrev()}
            >
              <Icon name="prev" />
            </Button>
            <Button
              iconOnly
              variant="ghost"
              className="lightbox-nav lightbox-nav--next"
              aria-label={t('viewer.next')}
              aria-disabled={!hasNext}
              onClick={() => hasNext && onNext()}
            >
              <Icon name="next" />
            </Button>
          </div>
          {infoOpen && (
            <InfoPanel
              photo={photo}
              detail={detail}
              failed={failed || !media}
              headingId={infoHeading}
              onClose={toggleInfo}
              lead={
                <>
                  {onFindSimilar && (
                    <Button className="info-similar" onClick={() => onFindSimilar(photo)}>
                      <Icon name="similar" />
                      {t('viewer.moreLikeThis')}
                    </Button>
                  )}
                  {people && (
                    <Suspense fallback={null}>
                      <PhotoPeople assetId={photo.id} boxes={media.kind === 'photo' && !showOther ? { on: showFaces, onChange: setShowFaces } : undefined} />
                    </Suspense>
                  )}
                  {own && (
                    <Suspense fallback={null}>
                      <PhotoTags key={photo.id} assetId={photo.id} />
                    </Suspense>
                  )}
                  {texts && (
                    <Suspense fallback={null}>
                      <PhotoText key={photo.id} assetId={photo.id} />
                    </Suspense>
                  )}
                </>
              }
              dateAction={
                onEditDate && (
                  <Button onClick={() => onEditDate(photo)}>
                    <Icon name="calendar" />
                    {t('viewer.editDate')}
                  </Button>
                )
              }
              locationAction={
                onSetLocation && (
                  <Button aria-keyshortcuts="L" onClick={() => onSetLocation(photo)}>
                    <Icon name="place" />
                    {t('locations.action')}
                  </Button>
                )
              }
            />
          )}
        </div>
        <div className="sr-only" aria-live="polite" aria-atomic="true">
          {announced.text}
        </div>
      </div>
    </Dialog>
  )
}
