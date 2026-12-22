import type { Ref } from 'react'
import { useTranslation } from 'react-i18next'
import type { Photo, ServerMedia } from '../types'
import { videoKey } from './videoKeys'

/**
 * A server video (OP-039): the native player with its controls, the proxy (or the original when it plays as is) and
 * the poster. Never autoplays. While the proxy is being made, or when it failed, the poster and a message instead.
 */
export function VideoView({ photo, media, videoRef }: { photo: Photo; media: ServerMedia; videoRef: Ref<HTMLVideoElement> }) {
  const { t } = useTranslation()
  const backdrop = media.placeholder ? { backgroundImage: `url("${media.placeholder}")` } : undefined
  if (media.videoStatus === 'ready' && media.videoUrl) {
    return (
      <div className="lightbox-media lightbox-video">
        <video
          ref={videoRef}
          src={media.videoUrl}
          poster={media.posterUrl ?? media.previewUrl ?? undefined}
          controls
          playsInline
          preload="metadata"
          tabIndex={0}
          aria-label={photo.name}
          aria-keyshortcuts="Space K M ArrowLeft ArrowRight"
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
      <p role="status">{media.videoStatus === 'failed' ? t('viewer.videoFailed') : t('viewer.videoProcessing')}</p>
    </div>
  )
}
