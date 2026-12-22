import { useEffect, useId, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import { formatNumber } from '../i18n/format'
import { fullPlaceName } from '../places/names'
import { LocationPicker } from '../places/LocationPicker'
import { PlaceCredit } from '../places/PlaceCredit'
import { pickerState, type PickerState } from '../places/position'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { ErrorSummary, type FormProblem } from '../ui/Form'
import { useAssetDetail } from '../viewer/assetDetail'
import { formatCoordinates } from '../viewer/format'
import { spotName, suggestNear, type LocationEdit, type NearSuggestion } from './api'
import './LocationDialog.css'

type Props = {
  ids: string[]
  /** The rows among them that are loaded (a big selection is not fetched for this). */
  photos: Photo[]
  /** Applies the edit; rejects when the server refused it (the dialog stays open and says why). `place` names it. */
  onApply: (edit: LocationEdit, place: string | null) => Promise<void>
  onClose: () => void
}

/** "14 minutes": how far apart two photos were taken. */
const minutes = (seconds: number) => formatNumber(Math.max(1, Math.round(Math.abs(seconds) / 60)), { style: 'unit', unit: 'minute', unitDisplay: 'long' })

/**
 * Sets where one photo or a selection was taken (OP-047): the same place as a photo of the same time, a place by name, a
 * pin on the map or exact coordinates. "Remove location" and "Reset to original" undo it. Only the library's record of
 * the position changes, never the file.
 */
export function LocationDialog({ ids, photos, onApply, onClose }: Props) {
  const { t } = useTranslation()
  const nearId = useId()
  const count = ids.length
  const only = count === 1 ? photos[0] : undefined
  const { detail } = useAssetDetail(only ? only.id : null, only?.server?.rev)
  const [position, setPosition] = useState<PickerState>(() => pickerState(only?.server?.location ?? null))
  // What the position is called, while it is the one that was picked by name.
  const [named, setNamed] = useState<{ name: string; lat: number; lon: number } | null>(null)
  const [near, setNear] = useState<NearSuggestion[]>([])
  const [attempt, setAttempt] = useState(0)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  const asked = ids.join()
  useEffect(() => {
    let gone = false
    // Without suggestions the dialog is the same, so a failure needs no words.
    suggestNear(asked.split(',')).then(
      (found) => !gone && setNear(found),
      () => {},
    )
    return () => {
      gone = true
    }
  }, [asked])

  const allLoaded = photos.length === count
  const someLocated = !allLoaded || photos.some((p) => p.server?.location)
  // Rows do not say whose a position is; the detail of a single photo does.
  const edited = only && detail ? (detail.locationEdit ?? null) !== null : true
  const original = only ? detail?.locationEdit?.original : null

  const problems: FormProblem[] = position.value ? [] : [{ fieldId: 'location-lat', message: t('picker.error.position') }]
  const shown = attempt > 0 ? problems : []

  async function apply(edit: LocationEdit, place: string | null = null) {
    if (busy) return
    setBusy(true)
    setFailure(null)
    try {
      await onApply(edit, place)
      onClose()
    } catch (error) {
      setBusy(false)
      setFailure(isApiError(error) && error.status === 412 ? t('locations.error.conflict') : errorText(t, error))
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    const at = position.value
    if (!at) return setAttempt((n) => n + 1)
    void apply({ mode: 'set', ...at }, named && named.lat === at.lat && named.lon === at.lon ? named.name : null)
  }

  const isAt = (at: { lat: number; lon: number }) => position.value?.lat === at.lat && position.value.lon === at.lon

  return (
    <Dialog open onClose={onClose} labelledBy="location-title" className="album-dialog location-dialog">
      <h2 id="location-title">{t('locations.title', { count })}</h2>
      <p className="field-hint">{t('locations.hint')}</p>
      <form onSubmit={submit} noValidate>
        <ErrorSummary problems={shown} attempt={attempt} />
        {near.length > 0 && (
          <div className="location-near" role="group" aria-labelledby={nearId}>
            <h3 id={nearId}>{t('locations.near.title')}</h3>
            <ul>
              {near.map((s) => (
                <li key={s.assetId}>
                  <button
                    type="button"
                    className="location-near__spot"
                    aria-pressed={isAt(s)}
                    onClick={() => {
                      setPosition(pickerState(s))
                      setNamed({ name: spotName(s), lat: s.lat, lon: s.lon })
                    }}
                  >
                    <strong>{spotName(s)}</strong>
                    <span>{s.seconds < 0
                        ? t('locations.near.before', { count, time: minutes(s.seconds) })
                        : t('locations.near.after', { count, time: minutes(s.seconds) })}</span>
                  </button>
                </li>
              ))}
            </ul>
            {near.some((s) => s.place) && <PlaceCredit />}
          </div>
        )}
        <LocationPicker
          id="location"
          state={position}
          onChange={setPosition}
          onPlace={(place) => setNamed({ name: fullPlaceName(place), lat: place.lat, lon: place.lon })}
          errors={{ lat: shown[0]?.message }}
        />
        {failure && (
          <p className="field-error" role="alert">
            {failure}
          </p>
        )}
        <div className="dialog-actions">
          {someLocated && (
            <Button variant="ghost" disabled={busy} onClick={() => void apply({ mode: 'remove' })}>
              {t('locations.remove')}
            </Button>
          )}
          {edited && (
            <Button
              variant="ghost"
              disabled={busy}
              title={only ? (original ? formatCoordinates(original.lat, original.lon) : t('locations.originalNone')) : undefined}
              onClick={() => void apply({ mode: 'reset' })}
            >
              {t('locations.reset')}
            </Button>
          )}
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" busy={busy} busyText={t('busy.saving')}>
            {t('locations.apply')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
