import type { ServerMedia } from '../types'

/** `thumb_s` (short edge 200) with `thumb_m` for 2x screens; `thumb_m` alone for tiles taller or wider than that. */
export function pickThumb(media: ServerMedia, width: number, height: number): { src: string | null; srcSet: string | null } {
  // Past what `thumb_m` (short edge 400) can fill, the preview (the large bento tiles on wide screens).
  if (Math.min(width, height) > 400 && media.previewUrl) return { src: media.previewUrl, srcSet: null }
  if (Math.min(width, height) > 200 && media.thumbMediumUrl) return { src: media.thumbMediumUrl, srcSet: null }
  return { src: media.thumbUrl, srcSet: media.thumbSrcSet }
}
