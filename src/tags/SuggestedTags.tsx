import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import '../i18n/tags'
import { useAction } from '../auth/useAction'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { nameOf, NOT_READY_MS, suggestedWords, switchWord, type SuggestedWord, type SuggestedWords } from './suggested'

/** "Suggested" on the Tags page: the words that some photos show, and those the user has switched off. */
export function SuggestedTags() {
  const { t } = useTranslation()
  const act = useAction()
  const [found, setFound] = useState<SuggestedWords | null>(null)
  const [failed, setFailed] = useState(false)
  /** Goes up to ask again. */
  const [round, setRound] = useState(0)
  const heading = useRef<HTMLHeadingElement>(null)
  const again = useCallback(() => {
    setFailed(false)
    setRound((n) => n + 1)
  }, [])

  useEffect(() => {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let tries = 0
    const later = () => {
      const wait = NOT_READY_MS[tries++]
      if (wait) timer = setTimeout(ask, wait)
      return !!wait
    }
    function ask() {
      suggestedWords(abort.signal).then(
        (answer) => {
          setFound(answer)
          if (answer.state === 'loading') later()
        },
        () => {
          if (!abort.signal.aborted && (tries === 0 || !later())) setFailed(true)
        },
      )
    }
    ask()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [round])

  if (found?.state === 'off') return null

  const turn = async (item: SuggestedWord, off: boolean) => {
    if (!(await act.run(() => switchWord(item.word, off), item.word))) return
    again()
    // The button goes with its row.
    heading.current?.focus()
  }
  const switchButton = (item: SuggestedWord, off: boolean) => {
    const name = nameOf(t, item)
    return (
      <Button variant="ghost" aria-label={off ? t('tags.suggest.offOf', { name }) : t('tags.suggest.onOf', { name })} onClick={() => void turn(item, off)} {...act.button(item.word)}>
        {off ? t('tags.suggest.off') : t('tags.suggest.on')}
      </Button>
    )
  }

  return (
    <section className="suggested-tags" aria-labelledby="suggested-title">
      <h2 id="suggested-title" ref={heading} tabIndex={-1}>
        {t('tags.suggest.title')}
      </h2>
      <p className="field-hint">{t('tags.suggest.lead')}</p>
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      {failed ? (
        <LoadFailed inline message={t('tags.suggest.failed')} onRetry={again} />
      ) : !found ? (
        <Loading shape="rows" label={t('tags.suggest.loading')} />
      ) : (
        <>
          {found.items.length > 0 ? (
            <ul role="list" className="tag-rows">
              {found.items.map((item) => (
                <li key={item.word}>
                  <Link to={`/tags/suggested/${encodeURIComponent(item.word)}`}>
                    <span className="tag-rows__name">{nameOf(t, item)}</span> <span className="tag-rows__count">{t('library.photoCount', { count: item.count })}</span>
                  </Link>
                  {switchButton(item, true)}
                </li>
              ))}
            </ul>
          ) : (
            found.state === 'ready' && <p role="status">{t('tags.suggest.none')}</p>
          )}
          {found.state === 'loading' && (
            <p className="field-hint" role="status">
              {t('tags.suggest.notReady')}
            </p>
          )}
          {found.off.length > 0 && (
            <details className="suggested-tags__off">
              <summary>{t('tags.suggest.offTitle', { count: found.off.length })}</summary>
              <ul role="list" className="tag-rows">
                {found.off.map((item) => (
                  <li key={item.word}>
                    <span className="tag-rows__name">{nameOf(t, item)}</span>
                    {switchButton(item, false)}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  )
}
