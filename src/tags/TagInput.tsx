import { useId, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/tags'
import { fold } from '../places/names'
import { cx } from '../ui/cx'
import { cleanName, MAX_NAME, sameName } from './api'
import { useTags } from './state'
import './tags.css'

type Props = {
  /** Names that are there already: not offered. */
  without: readonly string[]
  onAdd: (name: string) => void
  /** Hears of what is typed and not added yet. */
  onText?: (text: string) => void
}

/** Tags offered while typing. */
const OFFERED = 8

/**
 * Adds a tag by name: a combobox of the user's tags. Arrow keys move through it, Enter takes the marked one, or what
 * was typed; Esc closes the list.
 */
export function TagInput({ without, onAdd, onText }: Props) {
  const { t } = useTranslation()
  const id = useId()
  const [text, setText] = useState('')
  const [asked, setAsked] = useState(false)
  const [open, setOpen] = useState(false)
  /** The option the arrow keys are on. By its name: the list may still change around it. */
  const [marked, setMarked] = useState<string | null>(null)
  const list = useRef<HTMLUListElement>(null)
  const { tags } = useTags(asked)

  const name = cleanName(text)
  const wanted = fold(name)
  const offered = (tags ?? [])
    .filter((tag) => !without.some((w) => sameName(w, tag.name)) && fold(tag.name).includes(wanted))
    // Those that start with the text first, then the most used.
    .sort((a, b) => Number(fold(b.name).startsWith(wanted)) - Number(fold(a.name).startsWith(wanted)) || b.count - a.count)
    .slice(0, OFFERED)
  const isNew = name !== '' && ![...without, ...(tags ?? []).map((tag) => tag.name)].some((n) => sameName(n, name))
  const options = open ? [...offered.map((tag) => tag.name), ...(isNew ? [name] : [])] : []
  const active = marked === null ? -1 : options.indexOf(marked)

  function type(next: string) {
    setText(next)
    setOpen(next.trim() !== '')
    setMarked(null)
    onText?.(next)
  }
  function add(chosen: string) {
    type('')
    if (!without.some((n) => sameName(n, chosen))) onAdd(chosen)
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Escape' && options.length > 0) {
      // Closes the list only, not the dialog around it.
      e.preventDefault()
      e.stopPropagation()
      setOpen(false)
      setMarked(null)
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (!open) return setOpen(true)
      if (options.length === 0) return
      const next = e.key === 'ArrowDown' ? (active + 1) % options.length : active <= 0 ? options.length - 1 : active - 1
      setMarked(options[next]!)
      list.current?.children[next]?.scrollIntoView?.({ block: 'nearest' })
    } else if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
      const chosen = options[active] ?? name
      // Nothing typed: Enter is the form's, if there is one.
      if (!chosen) return
      e.preventDefault()
      add(chosen)
    }
  }

  return (
    <div className="tag-input" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setOpen(false)}>
      <div className="field">
        <label htmlFor={`${id}q`}>{t('tags.add')}</label>
        <input
          id={`${id}q`}
          className="input"
          type="text"
          role="combobox"
          autoComplete="off"
          autoCapitalize="off"
          enterKeyHint="done"
          maxLength={MAX_NAME}
          aria-autocomplete="list"
          aria-expanded={options.length > 0}
          aria-controls={options.length > 0 ? `${id}list` : undefined}
          aria-activedescendant={active >= 0 && options.length > 0 ? `${id}${active}` : undefined}
          value={text}
          onFocus={() => setAsked(true)}
          onChange={(e) => type(e.target.value)}
          onKeyDown={onKeyDown}
        />
      </div>
      {options.length > 0 && (
        <ul ref={list} id={`${id}list`} className="tag-input__list" role="listbox" aria-label={t('tags.title')}>
          {options.map((option, i) => (
            <li
              key={option}
              id={`${id}${i}`}
              role="option"
              aria-selected={i === active}
              className={cx(i === active && 'is-active')}
              // Keeps focus in the field, so the list is still there for the click.
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => add(option)}
            >
              {i < offered.length ? option : t('tags.new', { name: option })}
            </li>
          ))}
        </ul>
      )}
      <p className="sr-only" role="status">
        {options.length > 0 ? t('tags.found', { count: offered.length }) : ''}
      </p>
    </div>
  )
}
