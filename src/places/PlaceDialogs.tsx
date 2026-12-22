import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { ErrorSummary, TextField, type FormProblem } from '../ui/Form'
import {
  createPersonalPlace,
  DEFAULT_RADIUS_M,
  deletePersonalPlace,
  editPersonalPlace,
  MAX_NAME,
  MAX_RADIUS_M,
  MIN_RADIUS_M,
  renamePlace,
  resetPlaceName,
  type Place,
} from './api'
import { LocationPicker } from './LocationPicker'
import { placeName } from './names'
import { pickerState } from './position'

/** Runs a request once at a time; a failure is kept as text to show. */
function useRequest() {
  const { t } = useTranslation()
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  async function run(request: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setFailure(null)
    try {
      await request()
    } catch (error) {
      setFailure(isApiError(error) && error.code === 'too_many_places' ? t('places.error.tooMany') : errorText(t, error))
      setBusy(false)
    }
  }
  return { busy, failure, run }
}

const Failure = ({ text }: { text: string | null }) =>
  text && (
    <p className="field-error" role="alert">
      {text}
    </p>
  )

/** The user's own name for a place of the gazetteer ("Grandma's town"), or back to the original. */
export function RenamePlaceDialog({ place, onDone, onClose }: { place: Place; onDone: (place: Place) => void; onClose: () => void }) {
  const { t } = useTranslation()
  const [name, setName] = useState(placeName(place))
  const [error, setError] = useState<string | undefined>()
  const { busy, failure, run } = useRequest()

  const save = (request: () => Promise<Place>) =>
    void run(async () => {
      onDone(await request())
      onClose()
    })

  function submit(e: FormEvent) {
    e.preventDefault()
    const wanted = name.trim()
    if (!wanted) return setError(t('places.error.name'))
    // The original name is no name of one's own.
    save(() => (wanted === place.name ? resetPlaceName(place.id) : renamePlace(place.id, wanted)))
  }

  return (
    <Dialog open onClose={onClose} labelledBy="rename-place-title" className="album-dialog">
      <h2 id="rename-place-title">{t('places.rename.title', { name: place.name })}</h2>
      <form onSubmit={submit} noValidate>
        <TextField
          label={t('places.rename.label')}
          hint={t('places.rename.hint')}
          value={name}
          maxLength={MAX_NAME}
          error={error}
          autoCapitalize="words"
          onChange={(e) => {
            setName(e.target.value)
            setError(undefined)
          }}
        />
        <Failure text={failure} />
        <div className="dialog-actions">
          {place.customName !== null && (
            <Button variant="ghost" disabled={busy} onClick={() => save(() => resetPlaceName(place.id))}>
              {t('places.rename.reset', { name: place.name })}
            </Button>
          )}
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" busy={busy} busyText={t('busy.saving')}>
            {t('action.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/** A place of the user's own: a name, a position and a radius. Every photo within it is in the place. */
export function PersonalPlaceDialog({ place, onDone, onClose }: { place: Place | null; onDone: (place: Place) => void; onClose: () => void }) {
  const { t } = useTranslation()
  const [name, setName] = useState(place?.name ?? '')
  const [position, setPosition] = useState(() => pickerState(place))
  const [radius, setRadius] = useState(String(place?.radiusM ?? DEFAULT_RADIUS_M))
  const [attempt, setAttempt] = useState(0)
  const { busy, failure, run } = useRequest()

  const radiusM = /^\d+$/.test(radius.trim()) ? Number(radius) : NaN
  const radiusOk = radiusM >= MIN_RADIUS_M && radiusM <= MAX_RADIUS_M
  const problems: FormProblem[] = []
  if (!name.trim()) problems.push({ fieldId: 'personal-name', message: t('places.error.name') })
  if (!position.value) problems.push({ fieldId: 'personal-lat', message: t('picker.error.position') })
  if (!radiusOk) problems.push({ fieldId: 'personal-radius', message: t('places.error.radius', { min: MIN_RADIUS_M, max: MAX_RADIUS_M }) })
  const shown = attempt > 0 ? problems : []
  const errorOf = (id: string) => shown.find((p) => p.fieldId === id)?.message

  function submit(e: FormEvent) {
    e.preventDefault()
    if (problems.length > 0 || !position.value) return setAttempt((n) => n + 1)
    const input = { name: name.trim(), ...position.value, radiusM }
    void run(async () => {
      onDone(place ? await editPersonalPlace(place.id, input) : await createPersonalPlace(input))
      onClose()
    })
  }

  return (
    <Dialog open onClose={onClose} labelledBy="personal-place-title" className="album-dialog location-dialog">
      <h2 id="personal-place-title">{place ? t('places.personal.editTitle') : t('places.personal.newTitle')}</h2>
      <p className="field-hint">{t('places.personal.hint')}</p>
      <form onSubmit={submit} noValidate>
        <ErrorSummary problems={shown} attempt={attempt} />
        <TextField
          id="personal-name"
          label={t('places.personal.name')}
          placeholder={t('places.personal.namePlaceholder')}
          value={name}
          maxLength={MAX_NAME}
          autoCapitalize="words"
          error={errorOf('personal-name')}
          onChange={(e) => setName(e.target.value)}
        />
        <LocationPicker id="personal" state={position} onChange={setPosition} radiusM={radiusOk ? radiusM : null} errors={{ lat: errorOf('personal-lat') }} />
        <TextField
          id="personal-radius"
          label={t('places.personal.radius')}
          hint={t('places.personal.radiusHint')}
          type="number"
          inputMode="numeric"
          min={MIN_RADIUS_M}
          max={MAX_RADIUS_M}
          value={radius}
          error={errorOf('personal-radius')}
          onChange={(e) => setRadius(e.target.value)}
        />
        <Failure text={failure} />
        <div className="dialog-actions">
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" busy={busy} busyText={t('busy.saving')}>
            {t('action.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/** Asks before a personal place goes; its photos stay as they are. */
export function DeletePlaceDialog({ place, onDone, onClose }: { place: Place; onDone: () => void; onClose: () => void }) {
  const { t } = useTranslation()
  const { busy, failure, run } = useRequest()
  return (
    <Dialog open onClose={onClose} labelledBy="delete-place-title" className="album-dialog">
      <h2 id="delete-place-title">{t('places.personal.deleteTitle', { name: place.name })}</h2>
      <p>{t('places.personal.deleteBody')}</p>
      <Failure text={failure} />
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="danger"
          busy={busy}
          busyText={t('busy.deleting')}
          onClick={() =>
            void run(async () => {
              await deletePersonalPlace(place.id)
              onDone()
            })
          }
        >
          {t('places.personal.delete')}
        </Button>
      </div>
    </Dialog>
  )
}
