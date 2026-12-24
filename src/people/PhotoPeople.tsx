import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import '../i18n/ml'
import { Button } from '../ui/Button'
import { FacePicture } from './FacePicture'
import { usePhotoFaces } from './photoFaces'
import type { FaceInPhoto } from './types'
import './people.css'

type Props = {
  assetId: string
  /** The boxes over the picture; left out where there is no picture to draw them on (a video). */
  boxes?: { on: boolean; onChange: (on: boolean) => void }
}

/** Who is in the photo, in the viewer's info panel. Each links to the person's page, where they can be named. */
export default function PhotoPeople({ assetId, boxes }: Props) {
  const { t } = useTranslation()
  const { faces, failed, retry } = usePhotoFaces(assetId)
  return (
    <section className="photo-people" aria-labelledby="photo-people-title">
      <h4 id="photo-people-title">{t('people.title')}</h4>
      {failed ? (
        <p className="info-note">
          {t('people.photo.failed')}{' '}
          <Button variant="ghost" onClick={retry}>
            {t('error.retry')}
          </Button>
        </p>
      ) : !faces ? (
        <p className="info-note" role="status">
          {t('status.loading')}
        </p>
      ) : faces.length === 0 ? (
        <p className="info-note">{t('people.photo.none')}</p>
      ) : (
        <ul role="list">
          {faces.map((face) => (
            <li key={face.id}>
              <FaceChip face={face} />
            </li>
          ))}
        </ul>
      )}
      {boxes && (boxes.on || (faces && faces.length > 0)) && (
        <Button aria-pressed={boxes.on} onClick={() => boxes.onChange(!boxes.on)}>
          {t('people.photo.show')}
        </Button>
      )}
    </section>
  )
}

function FaceChip({ face }: { face: FaceInPhoto }) {
  const { t } = useTranslation()
  const content = (
    <>
      <FacePicture faceId={face.id} className="face-picture--small" />
      <span>{face.person?.name ?? t('people.unnamed')}</span>
    </>
  )
  if (!face.person) return <span className="face-chip">{content}</span>
  return (
    <Link className="face-chip" to={`/people/${encodeURIComponent(face.person.id)}`}>
      {content}
    </Link>
  )
}
