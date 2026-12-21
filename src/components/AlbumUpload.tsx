import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import type { AlbumAdds } from '../upload/albumAdds'
import type { UploadInput, UploadSnapshot } from '../upload/engine'
import { ACCEPT, fromFileList } from '../upload/files'
import { formatBytes } from '../upload/format'
import { Button } from '../ui/Button'
import { Icon } from './Icon'

/** What an album page needs to upload into the album (set when uploads go to a server). */
export type AlbumUploads = {
  /** Queues files for upload; each is added to the album when it finishes. */
  add(inputs: UploadInput[], albumId: string): void
  /** Files dropped anywhere on the window go to this album while it is set. */
  setDropTarget(target: { id: string; name: string } | null): void
  snapshot: UploadSnapshot
  adds: AlbumAdds | null
}

/** "Upload to this album": the file picker, and drag-and-drop onto the page, both into the album. */
export function AlbumUploadButton({ uploads, album }: { uploads: AlbumUploads; album: { id: string; name: string } }) {
  const { t } = useTranslation()
  const inputRef = useRef<HTMLInputElement>(null)
  const { setDropTarget } = uploads
  useEffect(() => {
    setDropTarget({ id: album.id, name: album.name })
    return () => setDropTarget(null)
  }, [setDropTarget, album.id, album.name])
  return (
    <>
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={ACCEPT}
        hidden
        data-testid="album-upload-input"
        onChange={(e) => {
          const files = e.currentTarget.files
          if (files?.length) uploads.add(fromFileList(files), album.id)
          e.currentTarget.value = ''
        }}
      />
      <Button onClick={() => inputRef.current?.click()}>
        <Icon name="upload" />
        {t('albumUpload.button')}
      </Button>
    </>
  )
}

const noSubscribe = () => () => {}

/**
 * Progress of the uploads going into this album, with the same bar as the upload panel, and the photos still
 * waiting to be added after their upload finished.
 */
export function AlbumUploadProgress({ uploads, albumId }: { uploads: AlbumUploads; albumId: string }) {
  const { t } = useTranslation()
  const { adds } = uploads
  const waiting = useSyncExternalStore(adds ? adds.subscribe : noSubscribe, () => adds?.pendingFor(albumId) ?? 0)
  const items = uploads.snapshot.items.filter((i) => i.albumId === albumId)
  const live = items.filter((i) => !['done', 'duplicate', 'failed', 'interrupted'].includes(i.state))
  if (live.length === 0 && waiting === 0) return null
  const finished = items.filter((i) => i.state === 'done' || i.state === 'duplicate').length
  const failed = items.filter((i) => i.state === 'failed').length
  const total = finished + live.length + failed
  const bytesTotal = items.reduce((n, i) => n + i.size, 0)
  const bytesDone = items.reduce((n, i) => n + i.bytesDone, 0)
  const percent = bytesTotal > 0 ? Math.min(100, Math.floor((bytesDone / bytesTotal) * 100)) : 0
  return (
    <div className="album-upload" data-testid="album-upload-progress">
      <p>
        {live.length > 0
          ? t('albumUpload.progress', { done: finished, total })
          : t('albumUpload.adding', { count: waiting })}
      </p>
      {live.length > 0 && (
        <div
          className="upload-bar upload-bar--overall"
          role="progressbar"
          aria-label={t('albumUpload.progressLabel')}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          aria-valuetext={t('upload.progress.valueText', { percent, done: formatBytes(bytesDone), total: formatBytes(bytesTotal) })}
        >
          <span style={{ inlineSize: `${percent}%` }} />
        </div>
      )}
    </div>
  )
}
