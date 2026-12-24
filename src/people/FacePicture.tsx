import { useState } from 'react'
import { Icon } from '../components/Icon'
import { cx } from '../ui/cx'
import { facePicture } from './picture'

/** A round picture of a face, or a figure while there is none. The words beside it name it, so it is decoration. */
export function FacePicture({ faceId, className }: { faceId: string | null; className?: string }) {
  const [failed, setFailed] = useState<string | null>(null)
  return (
    <span className={cx('face-picture', className)}>
      {faceId && failed !== faceId ? (
        <img src={facePicture(faceId)} alt="" loading="lazy" decoding="async" draggable={false} onError={() => setFailed(faceId)} />
      ) : (
        <Icon name="user" />
      )}
    </span>
  )
}
