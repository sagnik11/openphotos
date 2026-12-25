import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/search'
import { chipLabel } from '../components/chipLabel'
import { chipsOf, EMPTY_FILTERS } from '../filters/model'
import { formatList } from '../i18n/format'
import { FacePicture } from '../people/FacePicture'
import '../people/people.css'
import { Button } from '../ui/Button'
import { Chip } from '../ui/Chip'
import { VisuallyHidden } from '../ui/VisuallyHidden'
import { applyParts } from './apply'
import { loadNames, useNames } from './context'
import type { Choice } from './parse'
import { keepAsText, read, startAnew, type Chosen } from './understand'
import './search.css'

type Props = {
  /** What is in the box now. */
  text: string
  pathname: string
  boxRef: RefObject<HTMLInputElement | null>
  /** Enter was pressed and the names are not there yet. */
  waiting: boolean
  /** Searches as Enter does, with what some words mean. */
  onSearch: (text: string, chosen?: Chosen) => void
}

/**
 * Under the search box, over the page: what Enter will turn into filters, and what words may mean where that is not
 * certain. Nothing is filtered by itself.
 */
export default function SearchHelp({ text, pathname, boxRef, waiting, onSearch }: Props): ReactNode {
  const { t } = useTranslation()
  const { facets } = useNames()
  const rootRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(true)
  const [, setRefused] = useState(0)

  useEffect(() => {
    const box = boxRef.current
    if (!box) return
    const show = () => {
      setOpen(true)
      void loadNames()
    }
    const away = (e: Event) => {
      const at = e.target as Node
      if (at !== box && !rootRef.current?.contains(at)) setOpen(false)
    }
    void loadNames()
    box.addEventListener('focus', show)
    box.addEventListener('input', show)
    document.addEventListener('pointerdown', away)
    document.addEventListener('focusin', away)
    return () => {
      box.removeEventListener('focus', show)
      box.removeEventListener('input', show)
      document.removeEventListener('pointerdown', away)
      document.removeEventListener('focusin', away)
    }
  }, [boxRef])

  // Emptied: the next text is a new one.
  const empty = !text.trim()
  useEffect(() => {
    if (empty) startAnew()
  }, [empty])

  const { parts, offers } = read(text, pathname)
  const shown = open && !empty && (waiting || parts.length > 0 || offers.length > 0)

  useEffect(() => {
    if (!shown) return
    // Before the page's own Esc.
    const onKeyDown = (e: KeyboardEvent) => {
      const at = document.activeElement
      if (e.key !== 'Escape' || e.defaultPrevented || !(at === boxRef.current || rootRef.current?.contains(at))) return
      e.preventDefault()
      e.stopPropagation()
      boxRef.current?.focus()
      setOpen(false)
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [shown, boxRef])

  const label = (choice: Choice) =>
    choice.meaning.kind === 'favorites' ? t('nav.favorites') : chipsOf(applyParts(EMPTY_FILTERS, [choice])).map((chip) => chipLabel(chip, t, facets)).join('')
  const person = (choice: Choice) => (choice.meaning.kind === 'person' ? facets?.people?.find((p) => p.id === choice.entry?.id) : undefined)
  const filters = formatList(parts.map(label))

  const search = (chosen?: Chosen) => {
    // As after Enter: the on-screen keyboard makes room for what is found.
    if (!window.matchMedia?.('(pointer: coarse)').matches) boxRef.current?.focus()
    onSearch(text, chosen)
  }

  return (
    <div ref={rootRef} className="search-help-root">
      <VisuallyHidden role="status">{shown && filters ? t('understood.said', { filters }) : ''}</VisuallyHidden>
      {shown && (
        <div className="search-help" role="group" aria-label={t('understood.label')}>
          {waiting && <p className="search-help__line">{t('understood.waiting')}</p>}
          {!waiting && parts.length > 0 && (
            <>
              <p className="search-help__line">{t('understood.enter')}</p>
              <div className="search-help__row">
                {parts.map((part) => (
                  <Chip
                    key={part.key}
                    label={label(part)}
                    asText={{
                      words: part.words,
                      onClick: () => {
                        keepAsText(part.words)
                        setRefused((n) => n + 1)
                        boxRef.current?.focus()
                      },
                    }}
                  />
                ))}
                <Button variant="primary" onClick={() => search()}>
                  {t('understood.apply')}
                </Button>
              </div>
            </>
          )}
          {!waiting &&
            offers.map((offer) => (
              <div key={offer.start} role="group" aria-label={t('understood.which', { words: offer.words })}>
                <p className="search-help__line">{t('understood.which', { words: offer.words })}</p>
                <div className="search-help__row">
                  {offer.choices.map((choice) => {
                    const who = person(choice)
                    return (
                      <Button key={choice.key} className="search-help__choice" onClick={() => search({ words: offer.words, key: choice.key })}>
                        {who && <FacePicture faceId={who.coverFaceId} className="face-picture--small" />}
                        <span>
                          {who?.name ?? label(choice)}
                          {(who || choice.entry?.detail) && <small>{who ? t('understood.photos', { count: who.count }) : choice.entry?.detail}</small>}
                        </span>
                      </Button>
                    )
                  })}
                </div>
              </div>
            ))}
        </div>
      )}
    </div>
  )
}
