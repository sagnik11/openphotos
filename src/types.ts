/**
 * `trash` lists the Trash, `shared` is an album someone else shared with the user (`/shared/:albumId`), `places` the
 * photos of one place (`/places/:placeId`, OP-046) and `people` those of one person (`/people/:id`), all server only; the other three are the library's views.
 */
export type View = 'photos' | 'favorites' | 'albums' | 'trash' | 'shared' | 'places' | 'people'

export type Photo = {
  id: string
  name: string
  /** The image a tile shows: a data URL in the browser-only library, the thumbnail URL on a server. */
  url: string
  createdAt: number
  favorite: boolean
  /** The album name in the browser-only library; empty on a server (albums are many-to-many there). */
  album: string
  /** Present only for photos from an OpenPhotos server (OP-030). */
  server?: ServerMedia
}

/** pending: not processed yet; failed: no preview could be made; unsupported: no preview for this kind of file yet. */
export type MediaStatus = 'pending' | 'ready' | 'failed' | 'unsupported'

export type ServerMedia = {
  kind: 'photo' | 'video'
  fileName: string
  mime: string
  isRaw: boolean
  /** The other file of a RAW+JPEG pair (shown as one tile, the JPEG): its original, for download. */
  pair: { id: string; fileName: string; mime: string; isRaw: boolean; downloadUrl: string } | null
  /** For If-Match on edits. */
  rev: number
  /** The original's size in bytes, the camera and when it was uploaded (the list view's columns). */
  bytes?: number | null
  cameraMake?: string | null
  cameraModel?: string | null
  uploadedAt?: string
  /** The capture date as the server holds it: the wall clock as written, its zone offset when known, and where it came from (`user`: edited). */
  takenAt: { local: string | null; tzOffsetMin: number | null; source: string | null }
  /** For an edited date (`takenAt.source === 'user'`): the date the file said, which "Revert to original date" restores; null when unknown. */
  takenAtOriginal: { local: string | null; tzOffsetMin: number | null; source: string | null } | null
  /** Where it was taken; null without a location, and on another person's photo unless they included it. */
  location?: { lat: number; lon: number } | null
  /** The timeline key; lists are ordered by (sortKey desc, id desc). */
  sortKey: string
  width: number | null
  height: number | null
  durationMs: number | null
  /** The ThumbHash decoded to a data URL, shown while the thumbnail loads. */
  placeholder: string | null
  color: string | null
  status: MediaStatus
  error: string | null
  /** Videos: whether `videoUrl` plays yet. */
  videoStatus: 'pending' | 'ready' | 'failed' | null
  thumbUrl: string | null
  /** `thumb_s 1x, thumb_m 2x` once the server has made both sizes; null until then (``thumbUrl`` is `thumb`). */
  thumbSrcSet: string | null
  /** `thumb_m` (short edge 400), for tiles too big for `thumb_s` at 1x (the timeline's taller rows); null until made. */
  thumbMediumUrl: string | null
  previewUrl: string | null
  /** The deep-zoom manifest (`tiles/manifest?v=`) of a large photo, once the server has made its tile pyramid (OP-039). */
  tilesUrl: string | null
  originalUrl: string
  downloadUrl: string
  videoUrl: string | null
  posterUrl: string | null
  /** Another person's photo in a shared album (the owner's own photos in their album, or a contributor's): the display name; null for the user's own. */
  ownerName: string | null
  /** Set on a photo listed by the Trash: when it was trashed, when it is purged and the whole days left. */
  trash: { trashedAt: string; purgeAt: string; daysRemaining: number } | null
}

/** The signed-in user's relation to an album: its owner, or the role of the share it reached them by (SHR-5). */
export type AlbumRole = 'owner' | 'viewer' | 'contributor'

/** An album card. In the browser-only library the id is the album name. */
export type AlbumSummary = {
  id: string
  name: string
  count: number
  coverUrl: string | null
  /** Server albums: `owner`, or `viewer` / `contributor` for an album shared with the user. Absent means owner. */
  role?: AlbumRole
  /** Shared with the user: the owner's display name. */
  ownerName?: string | null
  /** The owner's albums: how many people it is shared with, pending invites included. */
  sharedWith?: number
  /** Shared with the user: when the share became active (ISO). */
  sharedAt?: string | null
}
