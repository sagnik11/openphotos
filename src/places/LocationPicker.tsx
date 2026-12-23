import { lazy, Suspense, useId, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { WORLD } from '../map/geo'
import { useTheme } from '../theme'
import { hasWebGL, mapStyleUrl } from '../map/support'
import { TextField } from '../ui/Form'
import type { Place } from './api'
import { PlaceSearch } from './PlaceSearch'
import { pickerState, settled, typed, type PickerState } from './position'
import './picker.css'

const PickMap = lazy(() => import('../map/PickMap'))

type Props = {
  state: PickerState
  onChange: (next: PickerState) => void
  /** Draws a circle around the pin (a personal place). */
  radiusM?: number | null
  /** A place was chosen from the search (its position is already in `onChange`). */
  onPlace?: (place: Place) => void
  /** Prefix of the field ids, for links from an error summary: `<id>-lat`, `<id>-lon`. */
  id: string
  errors?: { lat?: string; lon?: string }
}

/**
 * Chooses a position (OP-046, OP-047): by a place's name, with a pin on the map, or as coordinates. The three stay in
 * step. The map is a help, not a need: without WebGL the search and the fields do everything.
 */
export function LocationPicker({ state, onChange, radiusM = null, onPlace, id, errors = {} }: Props) {
  const { t, i18n } = useTranslation()
  const theme = useTheme()
  const hintId = useId()
  const webgl = useMemo(hasWebGL, [])
  const [failed, setFailed] = useState(false)

  return (
    <div className="location-picker">
      <PlaceSearch
        label={t('picker.search.label')}
        hint={t('picker.search.hint')}
        onPick={(place) => {
          onChange(pickerState({ lat: place.lat, lon: place.lon }))
          onPlace?.(place)
        }}
      />
      {webgl && !failed ? (
        <Suspense
          fallback={
            <p className="map-stage pick-map map-stage__status" role="status">
              {t('map.loading')}
            </p>
          }
        >
          <PickMap
            styleUrl={mapStyleUrl(i18n.resolvedLanguage, theme)}
            value={state.value}
            radiusM={radiusM}
            start={WORLD}
            onPick={(value) => onChange(pickerState(value))}
            onFail={() => setFailed(true)}
          />
        </Suspense>
      ) : (
        <p className="field-hint" role="note">
          {t('picker.noMap')}
        </p>
      )}
      <fieldset className="location-picker__fields" onBlur={() => settled(state) !== state && onChange(settled(state))}>
        <legend>{t('picker.coordinates')}</legend>
        <p className="field-hint" id={hintId}>
          {t('picker.coordinatesHint')}
        </p>
        <TextField id={`${id}-lat`} label={t('picker.latitude')} inputMode="text" autoComplete="off" value={state.lat} error={errors.lat} onChange={(e) => onChange(typed(state, 'lat', e.target.value))} />
        <TextField id={`${id}-lon`} label={t('picker.longitude')} inputMode="text" autoComplete="off" value={state.lon} error={errors.lon} onChange={(e) => onChange(typed(state, 'lon', e.target.value))} />
      </fieldset>
    </div>
  )
}
