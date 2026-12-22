import { useState, type Ref } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { checkFile } from '../download/foreign'
import type { Photo, ServerMedia } from '../types'
import { videoKey } from './videoKeys'

/**
 * A server video (OP-039): the native player with its controls, the proxy (or the original when it plays as is) and
 * the poster. Never autoplays. While the proxy is being made, or when it failed, the poster and a message instead.
 * Another person's video that plays as the original may be refused (its location cannot be removed, OP-063): the
 * player cannot say so, so the server is asked and the message shown.
 */
export function VideoView({ photo, media, videoRef }: { photo: Photo; media: ServerMedia; videoRef: Ref<HTMLVideoElement> }) {
  const { t } = useTranslation()
  const [refused, setRefused] = useState<string | null>(null)
  const url = media.videoUrl
  const backdrop = media.placeholder ? { backgroundImage: `url("${media.placeholder}")` } : undefined
  if (media.videoStatus === 'ready' && url && refused !== url) {
    return (
      <div className="lightbox-media lightbox-video">
        <video
          ref={videoRef}
          src={url}
          poster={media.posterUrl ?? media.previewUrl ?? undefined}
          controls
          playsInline
          preload="metadata"
          tabIndex={0}
          aria-label={photo.name}
          aria-keyshortcuts="Space K M ArrowLeft ArrowRight"
          onError={() => {
            if (media.ownerName === null) return
            checkFile(url).catch((error: unknown) => {
              if (isApiError(error) && error.code === 'location_not_removable') setRefused(url)
            })
          }}
          onKeyDown={(e) => {
            if (videoKey(e.currentTarget, e)) {
              e.preventDefault()
              e.stopPropagation()
            }
          }}
        />
      </div>
    )
  }
  return (
    <div className="lightbox-media lightbox-state" style={backdrop}>
      {media.posterUrl && <img src={media.posterUrl} alt="" />}
      <p role="status">{url && refused === url ? t('viewer.videoLocation') : media.videoStatus === 'failed' ? t('viewer.videoFailed') : t('viewer.videoProcessing')}</p>
    </div>
  )
}
