import type { KeyboardEvent } from 'react'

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
export function videoKey(video: HTMLVideoElement, e: Pick<KeyboardEvent, 'key' | 'altKey' | 'ctrlKey' | 'metaKey'>): boolean {
  if (e.altKey || e.ctrlKey || e.metaKey) return false
  switch (e.key) {
    case ' ':
    case 'k':
    case 'K':
      togglePlay(video)
      return true
    case 'm':
    case 'M':
      video.muted = !video.muted
      return true
    case 'ArrowLeft':
      video.currentTime = Math.max(0, video.currentTime - SEEK_SECONDS)
      return true
    case 'ArrowRight':
      video.currentTime = Number.isFinite(video.duration) ? Math.min(video.duration, video.currentTime + SEEK_SECONDS) : video.currentTime + SEEK_SECONDS
      return true
    default:
      return false
  }
}
