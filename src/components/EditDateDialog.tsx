import { useMemo, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import { fromInputValue, MAX_YEAR, MIN_YEAR, parseShift, previewEdit, toInputValue, type DateEdit, type Preview, type Taken } from '../dates/edit'
import { formatWallClock } from '../dates/format'
import { browserZone, formatOffset, isZone, timeZones, zoneLabel } from '../dates/zones'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { ErrorSummary, SelectField, TextField, type FormProblem } from '../ui/Form'
import './EditDateDialog.css'

type Mode = 'set' | 'shift' | 'zone'

type Props = {
  /** The selection's rows that are loaded, in order; the first one drives the preview. */
  photos: Photo[]
  /** How many photos the edit applies to (the selection may be larger than what is loaded). */
  count: number
  /** Applies the edit; rejects when the server refused it (the dialog stays open and says why). */
  onApply: (edit: DateEdit) => Promise<void>
  onClose: () => void
}

const takenOf = (photo: Photo | undefined): Taken => ({
  local: photo?.server?.takenAt.local ?? null,
  tzOffsetMin: photo?.server?.takenAt.tzOffsetMin ?? null,
})

/**
 * Correct the capture date (OP-042) of one photo or a selection: set a date and time, shift by an amount, or change
 * the time zone only, with a live "before -> after" of the first photo, and "Revert to original date" for photos
 * whose date was edited before. The dates live in the database; the files are never changed.
 */
export function EditDateDialog({ photos, count, onApply, onClose }: Props) {
  const { t } = useTranslation()
  const first = photos[0]
  const firstTaken = takenOf(first)
  const [mode, setMode] = useState<Mode>('set')
  const [local, setLocal] = useState(firstTaken.local ? toInputValue(firstTaken.local) : '')
  const [setZone, setSetZone] = useState('')
  const [shift, setShift] = useState({ days: '', hours: '1', minutes: '' })
  const [zone, setZoneChoice] = useState(() => browserZone() ?? '')
  const [keep, setKeep] = useState<'wall' | 'instant'>('wall')
  const [attempt, setAttempt] = useState(0)
  const [submitted, setSubmitted] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const zones = useMemo(() => timeZones(), [])
  const edited = photos.some((p) => p.server?.takenAt.source === 'user') || photos.length < count

  // The edit the fields mean right now, and what is wrong with them.
  const problems: FormProblem[] = []
  let edit: DateEdit | null = null
  if (mode === 'set') {
    const wall = fromInputValue(local)
    if (wall === null) problems.push({ fieldId: 'date-local', message: t('dates.error.dateInvalid') })
    else if (Number(wall.slice(0, 4)) < MIN_YEAR || Number(wall.slice(0, 4)) > MAX_YEAR) {
      problems.push({ fieldId: 'date-local', message: t('dates.error.range', { min: String(MIN_YEAR), max: String(MAX_YEAR) }) })
    } else edit = { mode: 'set', local: wall, timeZone: setZone && isZone(setZone) ? setZone : null }
  } else if (mode === 'shift') {
    const amount = parseShift(shift)
    if (!amount) problems.push({ fieldId: 'date-days', message: t('dates.error.shift') })
    else edit = { mode: 'shift', ...amount }
  } else if (!zone || !isZone(zone)) {
    problems.push({ fieldId: 'date-zone', message: t('dates.error.zone') })
  } else edit = { mode: 'zone', timeZone: zone, keep }

  const preview: Preview | null = edit && firstTaken ? previewEdit(firstTaken, edit) : null
  const showOffsets = mode === 'zone'
  const describe = (taken: { local: string; tzOffsetMin: number | null }) =>
    formatWallClock(taken.local) + (showOffsets && taken.tzOffsetMin !== null ? ` (${formatOffset(taken.tzOffsetMin)})` : '')

  async function apply(change: DateEdit) {
    setBusy(true)
    setFailure(null)
    try {
      await onApply(change)
      onClose()
    } catch (error) {
      setBusy(false)
      setFailure(
        isApiError(error) && error.status === 412
          ? t('dates.error.conflict')
          : isApiError(error) && error.status === 422
            ? t('dates.error.invalid')
            : errorText(t, error),
      )
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    setSubmitted(true)
    if (!edit) return setAttempt((n) => n + 1)
    void apply(edit)
  }

  const original = count === 1 ? first?.server?.takenAtOriginal : null
  const fieldProblems = submitted ? problems : []
  const errorOf = (id: string) => fieldProblems.find((p) => p.fieldId === id)?.message
  const modes: Array<{ value: Mode; label: string }> = [
    { value: 'set', label: t('dates.mode.set') },
    { value: 'shift', label: t('dates.mode.shift') },
    { value: 'zone', label: t('dates.mode.zone') },
  ]

  return (
    <Dialog open onClose={onClose} labelledBy="edit-date-title" className="album-dialog date-dialog">
      <h2 id="edit-date-title">{t('dates.title', { count })}</h2>
      <form onSubmit={submit} noValidate>
        <ErrorSummary problems={fieldProblems} attempt={attempt} />
        <fieldset className="date-modes">
          <legend>{t('dates.mode.legend')}</legend>
          {modes.map((m) => (
            <label key={m.value} className="date-choice">
              <input type="radio" name="date-mode" value={m.value} checked={mode === m.value} onChange={() => setMode(m.value)} />
              <span>{m.label}</span>
            </label>
          ))}
        </fieldset>

        {mode === 'set' && (
          <>
            <TextField
              id="date-local"
              type="datetime-local"
              step={1}
              label={t('dates.field.dateTime')}
              value={local}
              error={errorOf('date-local')}
              onChange={(e) => setLocal(e.target.value)}
            />
            <SelectField
              id="date-set-zone"
              label={t('dates.field.zone')}
              hint={t('dates.field.zoneHint')}
              value={setZone}
              onChange={setSetZone}
              options={[{ value: '', label: t('dates.zone.keep') }, ...zones.map((z) => ({ value: z, label: zoneLabel(z) }))]}
            />
          </>
        )}
        {mode === 'shift' && (
          <fieldset className="date-shift">
            <legend>{t('dates.field.shift')}</legend>
            <p className="field-hint">{t('dates.field.shiftHint')}</p>
            <div className="date-shift__fields">
              <TextField
                id="date-days"
                type="number"
                step={1}
                inputMode="numeric"
                label={t('dates.field.days')}
                value={shift.days}
                error={errorOf('date-days')}
                onChange={(e) => setShift({ ...shift, days: e.target.value })}
              />
              <TextField
                id="date-hours"
                type="number"
                step={1}
                inputMode="numeric"
                label={t('dates.field.hours')}
                value={shift.hours}
                onChange={(e) => setShift({ ...shift, hours: e.target.value })}
              />
              <TextField
                id="date-minutes"
                type="number"
                step={1}
                inputMode="numeric"
                label={t('dates.field.minutes')}
                value={shift.minutes}
                onChange={(e) => setShift({ ...shift, minutes: e.target.value })}
              />
            </div>
          </fieldset>
        )}
        {mode === 'zone' && (
          <>
            <SelectField
              id="date-zone"
              label={t('dates.field.zone')}
              value={zone}
              onChange={setZoneChoice}
              options={[{ value: '', label: t('dates.zone.choose') }, ...zones.map((z) => ({ value: z, label: zoneLabel(z) }))]}
            />
            {errorOf('date-zone') && <p className="field-error">{errorOf('date-zone')}</p>}
            <fieldset className="date-modes">
              <legend>{t('dates.keep.legend')}</legend>
              <label className="date-choice">
                <input type="radio" name="date-keep" checked={keep === 'wall'} onChange={() => setKeep('wall')} />
                <span>{t('dates.keep.wall')}</span>
              </label>
              <label className="date-choice">
                <input type="radio" name="date-keep" checked={keep === 'instant'} onChange={() => setKeep('instant')} />
                <span>{t('dates.keep.instant')}</span>
              </label>
            </fieldset>
          </>
        )}

        <p className="date-preview" role="status" aria-live="polite" data-testid="date-preview">
          {preview?.ok && first && firstTaken.local
            ? t('dates.preview', { count, from: describe({ local: firstTaken.local, tzOffsetMin: firstTaken.tzOffsetMin }), to: describe(preview) })
            : preview?.ok
              ? t('dates.previewTo', { count, to: describe(preview) })
              : preview
                ? t(`dates.previewFail.${preview.reason}`)
                : ''}
        </p>
        {failure && (
          <p className="field-error" role="alert">
            {failure}
          </p>
        )}
        <div className="dialog-actions date-actions">
          {edited && (
            <Button variant="ghost" disabled={busy} onClick={() => void apply({ mode: 'revert' })}>
              {t('dates.revert')}
            </Button>
          )}
          {original?.local && <span className="date-original">{t('dates.original', { date: formatWallClock(original.local) })}</span>}
          <span className="date-actions__spacer" />
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" busy={busy} busyText={t('busy.saving')}>
            {t('dates.apply')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
