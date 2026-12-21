import type { AlbumSummary } from '../types'

/**
 * Placeholder for sharing an album by email (SHR-5): the album header keeps a place for a "Share" button and a
 * "Shared with" row of avatars, which come once the sharing server API lands. It renders nothing until then, so
 * there is never a button that does nothing; fill it in here and the header lays it out (`.album-header__share`,
 * hidden while empty).
 */
export function AlbumShareSlot({ album }: { album: AlbumSummary }) {
  void album
  return null
}
