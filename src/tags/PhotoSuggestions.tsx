import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/tags'
import { useAction } from '../auth/useAction'
import { Icon } from '../components/Icon'
import { onTagsChanged } from './state'
import { answerWord, nameOf, suggestedFor, type SuggestedWord } from './suggested'

type Props = {
  assetId: string
  /** The last suggestion is answered: focus has to go somewhere else. */
  onDone: () => void
}

/** A few tags that may fit a photo. Yes puts the tag on it, no is remembered. Nothing shows while there are none. */
export function PhotoSuggestions({ assetId, onDone }: Props) {
  const { t } = useTranslation()
  const act = useAction()
  const [words, setWords] = useState<SuggestedWord[]>([])
  const [said, setSaid] = useState('')
  const list = useRef<HTMLUListElement>(null)
  const asked = useRef<AbortController | null>(null)

  const load = useCallback(() => {
    asked.current?.abort()
    const abort = (asked.current = new AbortController())
    suggestedFor(assetId, abort.signal).then(
      (items) => !abort.signal.aborted && setWords(items),
      () => {
        // They are an extra: without them the tags work as ever.
      },
    )
  }, [assetId])
  useEffect(() => {
    load()
    const leave = onTagsChanged(load)
    return () => {
      leave()
      asked.current?.abort()
    }
  }, [load])

  /** The place of the word that was just answered. Its buttons are gone, so the next one gets the focus. */
  const answered = useRef<number | null>(null)
  useEffect(() => {
    if (answered.current === null) return
    const rows = list.current?.children
    const next = rows?.[Math.min(answered.current, rows.length - 1)]?.querySelector('button')
    answered.current = null
    if (next) next.focus()
    else onDone()
  }, [words, onDone])

  const answer = (item: SuggestedWord, yes: boolean) =>
    act.run(async () => {
      const name = nameOf(t, item)
      await answerWord(item.word, name, yes ? { yes: [assetId] } : { no: [assetId] })
      answered.current = words.indexOf(item)
      setWords((now) => now.filter((other) => other.word !== item.word))
      setSaid(yes ? t('tags.photo.added', { name }) : t('tags.suggest.refused', { name }))
    })

  return (
    <>
      {words.length > 0 && (
        <div className="photo-suggestions" role="group" aria-label={t('tags.suggest.title')}>
          <p className="info-note">{t('tags.suggest.photo')}</p>
          <ul ref={list} role="list" className="tag-list">
            {words.map((item) => {
              const name = nameOf(t, item)
              return (
                <li key={item.word} className="chip chip--suggested">
                  <button
                    type="button"
                    className="chip__add"
                    aria-label={t('tags.suggest.add', { name })}
                    aria-disabled={act.pending || undefined}
                    onClick={() => !act.pending && void answer(item, true)}
                  >
                    <Icon name="plus" />
                    {name}
                  </button>
                  <button
                    type="button"
                    className="chip__remove"
                    aria-label={t('tags.suggest.refuse', { name })}
                    aria-disabled={act.pending || undefined}
                    onClick={() => !act.pending && void answer(item, false)}
                  >
                    <Icon name="close" />
                  </button>
                </li>
              )
            })}
          </ul>
        </div>
      )}
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <p className="sr-only" role="status">
        {said}
      </p>
    </>
  )
}
