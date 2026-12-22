import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { spotName, type DaySuggestion } from './api'
import type { DaySuggestions } from './useDaySuggestions'
import './DayLocation.css'

type Props = {
  /** "2024-12-14". */
  day: string
  /** The day as its header says it. */
  label: string
  count: number
  suggestions: DaySuggestions
  /** Gives the day's photos the suggested place; resolves with whether that worked. */
  onApply: (suggestion: DaySuggestion) => Promise<boolean>
  /** Opens the dialog for the day's photos. */
  onChoose: () => void
}

/**
 * In a day's header of the "No location" view (OP-047): the place its other photos were taken at, as a button that sets
 * it for all of these, and "Set location…" to choose one. Nothing is set without a click.
 */
export function DayLocation({ day, label, count, suggestions, onApply, onChoose }: Props) {
  const { t } = useTranslation()
  const { want, generation } = suggestions
  const [busy, setBusy] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  useEffect(() => want(day), [want, day, generation])
  const suggestion = suggestions.of(day)

  async function apply() {
    if (busy || !suggestion) return
    // The day goes, and its button with it: the focus moves on to a neighbouring day's, for the keyboard.
    const all = [...document.querySelectorAll<HTMLElement>('.day-location')]
    const at = root.current ? all.indexOf(root.current) : -1
    const held = root.current?.contains(document.activeElement)
    setBusy(true)
    const done = await onApply(suggestion)
    setBusy(false)
    if (!done || !held) return
    const next = [all[at + 1], all[at - 1]].find((el) => el?.isConnected)
    next?.querySelector('button')?.focus({ preventScroll: true })
  }

  return (
    <div ref={root} className="day-location">
      {suggestion && (
        <button
          type="button"
          className="day-location__use"
          aria-disabled={busy || undefined}
          aria-label={t('locations.day.use', { place: spotName(suggestion), count, date: label })}
          title={t('locations.day.why', { place: spotName(suggestion), count: suggestion.count })}
          onClick={() => void apply()}
        >
          <Icon name="place" />
          <span>{t('locations.day.useShort', { place: spotName(suggestion, { short: true }) })}</span>
        </button>
      )}
      <button type="button" className="day-location__choose" aria-label={t('locations.day.choose', { count, date: label })} onClick={onChoose}>
        {t('locations.day.chooseShort')}
      </button>
    </div>
  )
}
