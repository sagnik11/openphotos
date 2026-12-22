import type { KeyboardEvent } from 'react'
import { matchCommand } from '../keys/shortcuts'

/** Seconds the arrow keys seek while the video has focus (04-browse-sort-filter.md section 3.5). */
export const SEEK_SECONDS = 5

export function togglePlay(video: HTMLVideoElement) {
  if (video.paused || video.ended) void video.play().catch(() => {})
  else video.pause()
}

/**
 * The keys of a focused video: Space or K play and pause, M mutes, Left and Right seek. Returns whether the key was
 * handled (the viewer then does not also step to another photo).
 */
export function videoKey(video: HTMLVideoElement, e: Pick<KeyboardEvent, 'key' | 'altKey' | 'ctrlKey' | 'metaKey' | 'shiftKey'>): boolean {
  switch (matchCommand(e, ['playPause', 'mute', 'seek'])) {
    case 'playPause':
      togglePlay(video)
      return true
    case 'mute':
      video.muted = !video.muted
      return true
    case 'seek': {
      const to = video.currentTime + (e.key === 'ArrowLeft' ? -SEEK_SECONDS : SEEK_SECONDS)
      video.currentTime = Math.max(0, Number.isFinite(video.duration) ? Math.min(video.duration, to) : to)
      return true
    }
    default:
      return false
  }
}
