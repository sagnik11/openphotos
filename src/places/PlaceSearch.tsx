import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { cx } from '../ui/cx'
import { searchPlaces, type Attribution, type Place } from './api'
import { PlaceCredit } from './PlaceCredit'
import { placeName, placeParents } from './names'

type Props = {
  label: string
  hint?: string
  onPick: (place: Place) => void
}

type Answer = { text: string; results: Place[]; attribution: Attribution | null; problem: 'failed' | 'unavailable' | null }

/** Typing pauses this long before the server is asked. */
export const SEARCH_DEBOUNCE_MS = 200

/**
 * Finds any place of the gazetteer by name (`GET /api/places/search`, on this server only): a combobox whose list
 * says what each place is in. Arrow keys move through it, Enter picks, Esc closes it.
 */
export function PlaceSearch({ label, hint, onPick }: Props) {
  const { t } = useTranslation()
  const id = useId()
  const [text, setText] = useState('')
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const list = useRef<HTMLUListElement>(null)
  const wanted = text.trim()

  useEffect(() => {
    if (!wanted || !open) return
    const abort = new AbortController()
    const timer = setTimeout(() => {
      searchPlaces(wanted, { signal: abort.signal }).then(
        (data) => {
          setAnswer({ text: wanted, results: data.results, attribution: data.attribution, problem: null })
          setActive(-1)
        },
        (error: unknown) => {
          if (abort.signal.aborted) return
          setAnswer({ text: wanted, results: [], attribution: null, problem: isApiError(error) && error.code === 'places_unavailable' ? 'unavailable' : 'failed' })
        },
      )
    }, SEARCH_DEBOUNCE_MS)
    return () => {
      clearTimeout(timer)
      abort.abort()
    }
  }, [wanted, open])

  const shown = open && wanted !== '' && answer !== null
  const results = shown ? answer.results : []
  const settled = answer?.text === wanted

  function pick(place: Place) {
    setText(placeName(place))
    setOpen(false)
    setActive(-1)
    onPick(place)
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Escape' && open && wanted !== '') {
      // Closes the list only, not the dialog around it.
      e.preventDefault()
      e.stopPropagation()
      setOpen(false)
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (!open) return setOpen(true)
      if (results.length === 0) return
      const next = e.key === 'ArrowDown' ? (active + 1) % results.length : active <= 0 ? results.length - 1 : active - 1
      setActive(next)
      list.current?.children[next]?.scrollIntoView?.({ block: 'nearest' })
    } else if (e.key === 'Enter' && open && wanted !== '') {
      // Never submits the form: with nothing marked it takes the first result, once that is for this text.
      e.preventDefault()
      const place = results[active] ?? (settled ? results[0] : undefined)
      if (place) pick(place)
    }
  }

  return (
    <div className="place-search" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setOpen(false)}>
      <div className="field">
        <label htmlFor={`${id}q`}>{label}</label>
        {hint && (
          <p className="field-hint" id={`${id}hint`}>
            {hint}
          </p>
        )}
        <input
          id={`${id}q`}
          className="input"
          type="text"
          role="combobox"
          autoComplete="off"
          spellCheck={false}
          aria-autocomplete="list"
          aria-expanded={results.length > 0}
          aria-controls={results.length > 0 ? `${id}list` : undefined}
          aria-activedescendant={active >= 0 ? `${id}${active}` : undefined}
          aria-describedby={hint ? `${id}hint` : undefined}
          value={text}
          onFocus={() => setOpen(true)}
          onChange={(e) => {
            setText(e.target.value)
            setOpen(true)
          }}
          onKeyDown={onKeyDown}
        />
      </div>
      {results.length > 0 && (
        <div className="place-search__panel">
          <ul ref={list} id={`${id}list`} role="listbox" aria-label={label}>
            {results.map((place, i) => (
              <li
                key={place.id}
                id={`${id}${i}`}
                role="option"
                aria-selected={i === active}
                className={cx(i === active && 'is-active')}
                // Keeps focus in the field, so the list is still there for the click.
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(place)}
              >
                <b>{placeName(place)}</b>
                <span>{place.kind === 'personal' ? t('places.yours') : placeParents(place) || t(`places.kind.${place.kind}`)}</span>
              </li>
            ))}
          </ul>
          <PlaceCredit attribution={answer?.attribution ?? undefined} />
        </div>
      )}
      <p className="field-hint" role="status">
        {shown && settled
          ? answer.problem
            ? t(`picker.search.${answer.problem}`)
            : results.length > 0
              ? t('picker.search.found', { count: results.length })
              : t('places.noMatch', { text: wanted })
          : ''}
      </p>
    </div>
  )
}
