import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import type { AlbumLocation, LocationSettings } from '../sharing/api'

type Props = {
  value: LocationSettings
  onChange: (change: Partial<LocationSettings>) => void
  /** The user's own files in the album: how many cannot be sent without their location. */
  files: AlbumLocation | null
  /** Whose access this is, for the names of the controls in a list of people. */
  who?: string
  /** Explain what each setting does under it (once per dialog; the rows of the people list only have the boxes). */
  explain?: 'person' | 'everyone'
  disabled?: boolean
}

/**
 * "Include location" (OP-063): whether other people get to know where the user's own photos in an album were taken.
 * Off unless switched on. While it is off, files whose location cannot be removed are not sent; the second box, there
 * only when the album has such files, allows them anyway. Only the person whose photos they are sees these boxes.
 */
export function LocationChoice({ value, onChange, files, who, explain, disabled }: Props) {
  const { t } = useTranslation()
  const id = useId()
  const stuck = files?.notRemovable ?? 0
  const askUncleaned = !value.includeLocation && (stuck > 0 || value.sendUncleaned)
  return (
    <div className="location-choice">
      <label className="location-choice__box">
        <input
          type="checkbox"
          checked={value.includeLocation}
          disabled={disabled}
          aria-label={who ? t('share.location.labelFor', { who }) : undefined}
          aria-describedby={explain ? `${id}-hint` : undefined}
          onChange={(e) => onChange({ includeLocation: e.target.checked })}
        />
        <span>{t('share.location.label')}</span>
      </label>
      {explain && (
        <p className="location-choice__hint" id={`${id}-hint`}>
          {t(`share.location.${value.includeLocation ? 'on' : 'off'}.${explain}`)}
        </p>
      )}
      {askUncleaned && (
        <>
          {explain && stuck > 0 && (
            <p className="location-choice__warning" id={`${id}-stuck`}>
              {t('share.location.stuck', { count: stuck })}
            </p>
          )}
          <label className="location-choice__box">
            <input
              type="checkbox"
              checked={value.sendUncleaned}
              disabled={disabled}
              aria-label={who ? t('share.location.uncleanedFor', { who }) : undefined}
              aria-describedby={explain && stuck > 0 ? `${id}-stuck` : undefined}
              onChange={(e) => onChange({ sendUncleaned: e.target.checked })}
            />
            <span>{t('share.location.uncleaned')}</span>
          </label>
        </>
      )}
    </div>
  )
}
