import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { initialsOf, sharingApi, takePendingShare, type PendingShare, type Share, type SharingApi } from '../sharing/api'
import type { AlbumSummary } from '../types'
import { Button } from '../ui/Button'
import { Icon } from './Icon'
import { ShareDialog } from './ShareDialog'

/** How many avatars show before "+N". */
const AVATARS = 4

/**
 * Sharing in the album header (SHR-5), for the album's owner: a "Shared with" row of initials (pending invites
 * included, with a dashed ring) and "+N", and the Share button. Both open the share dialog. Coming back from signing
 * in again for an invite, the dialog opens by itself and sends the share that needed it.
 */
export function AlbumShareSlot({ album, revision = 0, api = sharingApi }: { album: AlbumSummary; revision?: number; api?: SharingApi }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [retry, setRetry] = useState<PendingShare | null>(null)
  const [people, setPeople] = useState<Share[]>([])

  useEffect(() => {
    const pending = takePendingShare(album.id)
    if (pending) {
      setRetry(pending)
      setOpen(true)
    }
  }, [album.id])

  const sharedWith = album.sharedWith ?? 0
  useEffect(() => {
    if (sharedWith === 0) {
      setPeople([])
      return
    }
    let live = true
    api.list(album.id).then(
      (list) => live && setPeople(list),
      () => {},
    )
    return () => {
      live = false
    }
  }, [api, album.id, sharedWith, revision])

  const shown = people.slice(0, AVATARS)
  const more = people.length - shown.length
  return (
    <>
      {people.length > 0 && (
        <button
          type="button"
          className="avatar-row"
          aria-label={t('share.avatars', { count: people.length })}
          onClick={() => setOpen(true)}
        >
          {shown.map((share) => (
            <span
              key={share.id}
              className={share.status === 'pending' ? 'avatar avatar--pending' : 'avatar'}
              title={share.name ?? share.email}
              aria-hidden="true"
            >
              {initialsOf(share.name, share.email)}
            </span>
          ))}
          {more > 0 && (
            <span className="avatar avatar--more" aria-hidden="true">
              {t('share.more', { count: more })}
            </span>
          )}
        </button>
      )}
      <Button onClick={() => setOpen(true)}>
        <Icon name="share" />
        {t('share.button')}
      </Button>
      {open && (
        <ShareDialog
          album={album}
          retry={retry}
          revision={revision}
          api={api}
          onChange={setPeople}
          onClose={() => {
            setOpen(false)
            setRetry(null)
          }}
        />
      )}
    </>
  )
}
