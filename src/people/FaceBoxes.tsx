import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import '../i18n/ml'
import { usePhotoFaces } from './photoFaces'
import './people.css'

const percent = (part: number) => `${part * 100}%`

/** A box around each face, over the picture in the viewer: the stage moves and scales the layer they are in. */
export default function FaceBoxes({ assetId }: { assetId: string }) {
  const { t } = useTranslation()
  const { faces } = usePhotoFaces(assetId)
  return faces?.map(({ id, box: [x, y, w, h], person }) => {
    const name = person?.name ?? t('people.unnamed')
    const style = { left: percent(x), top: percent(y), width: percent(w), height: percent(h) }
    const label = <span className="face-box__name">{name}</span>
    return person ? (
      <Link key={id} className="face-box" style={style} to={`/people/${encodeURIComponent(person.id)}`} draggable={false} data-face-box="">
        {label}
      </Link>
    ) : (
      <span key={id} className="face-box" style={style}>
        {label}
      </span>
    )
  })
}
