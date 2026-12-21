import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { UploadInput } from '../upload/engine'
import { collectDropped, dragHasFiles } from '../upload/files'
import { Icon } from './Icon'

/**
 * Makes the whole window a drop target for files and folders. While a file drag is over the window an overlay
 * says so; it is a polite status message, so it is spoken too. Dropping is a pointer feature: the Upload menu
 * in the top bar does the same thing from the keyboard.
 */
export function UploadDropZone({ onInputs, albumName = null }: { onInputs: (inputs: UploadInput[]) => void; albumName?: string | null }) {
  const { t } = useTranslation()
  const [dragging, setDragging] = useState(false)
  const depth = useRef(0)
  const handler = useRef(onInputs)
  useEffect(() => {
    handler.current = onInputs
  })

  useEffect(() => {
    const enter = (e: DragEvent) => {
      if (!dragHasFiles(e.dataTransfer)) return
      depth.current++
      setDragging(true)
    }
    const over = (e: DragEvent) => {
      if (!dragHasFiles(e.dataTransfer)) return
      e.preventDefault() // required to allow a drop
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
    }
    const leave = (e: DragEvent) => {
      if (!dragHasFiles(e.dataTransfer)) return
      depth.current = Math.max(0, depth.current - 1)
      if (depth.current === 0) setDragging(false)
    }
    const drop = (e: DragEvent) => {
      if (!dragHasFiles(e.dataTransfer)) return
      e.preventDefault()
      depth.current = 0
      setDragging(false)
      // Entries must be read synchronously here; the walk itself is async.
      void collectDropped(e.dataTransfer!).then((inputs) => handler.current(inputs))
    }
    window.addEventListener('dragenter', enter)
    window.addEventListener('dragover', over)
    window.addEventListener('dragleave', leave)
    window.addEventListener('drop', drop)
    return () => {
      window.removeEventListener('dragenter', enter)
      window.removeEventListener('dragover', over)
      window.removeEventListener('dragleave', leave)
      window.removeEventListener('drop', drop)
    }
  }, [])

  if (!dragging) return null
  return (
    <div className="drop-overlay" role="status">
      <div className="drop-overlay__card">
        <Icon name="upload" />
        <strong>{albumName ? t('upload.drop.titleAlbum', { name: albumName }) : t('upload.drop.title')}</strong>
        <span>{t('upload.drop.body')}</span>
      </div>
    </div>
  )
}
