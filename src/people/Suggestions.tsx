import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import type { ToastInput } from '../hooks/useToast'
import { useShortcuts } from '../keys/useShortcuts'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { returnFocus } from '../ui/returnFocus'
import { answerSuggestion, getSuggestions, reloadPeople } from './api'
import { FacePicture } from './FacePicture'
import type { Suggestion } from './types'

/** After an answer the next question is on screen at once: a second tap on the button must not answer that one too. */
const DOUBLE_TAP_MS = 400

const keyOf = (s: Suggestion) => (s.kind === 'face' ? `f${s.face.id}:${s.person.id}` : `s${s.a.id}:${s.b.id}`)

/** One question at a time: is this the same person? The answer is sent while the next question is already there. */
export function Suggestions({ setToast }: { setToast: (toast: ToastInput) => void }) {
  const { t } = useTranslation()
  const [items, setItems] = useState<Suggestion[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const answered = useRef(new Set<string>())
  const answeredAt = useRef(0)
  const sending = useRef(Promise.resolve())

  useEffect(() => {
    const abort = new AbortController()
    // After the answers that are still on their way, or they would be asked again.
    void sending.current
      .then(() => getSuggestions(abort.signal))
      .then(
        (all) => !abort.signal.aborted && setItems(all.filter((s) => !answered.current.has(keyOf(s)))),
        () => !abort.signal.aborted && setFailed(true),
      )
    return () => abort.abort()
  }, [attempt])

  const again = () => {
    setFailed(false)
    setItems(null)
    setAttempt((n) => n + 1)
  }
  const current = items?.[0]

  // The buttons go with the last question.
  const done = items !== null && !current
  useEffect(() => {
    if (done && answeredAt.current) returnFocus()
  }, [done])

  const next = (answer: 'yes' | 'no' | 'skip') => {
    if (!current || !items) return false
    if (Date.now() - answeredAt.current < DOUBLE_TAP_MS) return
    answeredAt.current = Date.now()
    const key = keyOf(current)
    answered.current.add(key)
    const rest = items.slice(1)
    setItems(rest)
    // Skipped for this visit only.
    if (answer === 'skip') return
    // One after the other, in the order they were given.
    sending.current = sending.current.then(async () => {
      try {
        await answerSuggestion(current, answer === 'yes')
        if (answer === 'yes') void reloadPeople()
      } catch {
        answered.current.delete(key)
        setItems((now) => [current, ...(now ?? [])])
        setToast(t('people.suggest.notSaved'))
      }
    })
    // There may be more than one answer holds.
    if (rest.length === 0) setAttempt((n) => n + 1)
  }
  useShortcuts({ personYes: () => next('yes'), personNo: () => next('no'), personSkip: () => next('skip') }, !!current)

  if (failed) return <LoadFailed message={t('people.suggest.failed')} onRetry={again} />
  if (!items) return <Loading shape="cards" label={t('people.suggest.loading')} />
  if (!current) {
    return (
      <div className="empty" role="status">
        <Icon name="people" />
        <h2>{t('people.suggest.none')}</h2>
        <p>{t('people.suggest.noneBody')}</p>
      </div>
    )
  }
  const [left, right] = current.kind === 'face' ? [current.face.id, current.person.coverFaceId] : [current.a.coverFaceId, current.b.coverFaceId]
  const names = current.kind === 'face' ? [current.person.name] : [current.a.name, current.b.name]
  const name = names.find((n) => n !== null)
  return (
    <div className="suggestion">
      <div className="person-pair" key={keyOf(current)}>
        <FacePicture faceId={left} className="face-picture--large" />
        <FacePicture faceId={right} className="face-picture--large" />
      </div>
      <p className="suggestion__question" role="status">
        {current.kind === 'face' && name ? t('people.suggest.isIt', { name }) : name ? t('people.suggest.sameAs', { name }) : t('people.suggest.same')}
      </p>
      <div className="suggestion__answers">
        <Button size="lg" variant="primary" aria-keyshortcuts="Y" onClick={() => void next('yes')}>
          {t('people.suggest.yes')}
        </Button>
        <Button size="lg" aria-keyshortcuts="N" onClick={() => void next('no')}>
          {t('people.suggest.no')}
        </Button>
        <Button size="lg" variant="ghost" aria-keyshortcuts="ArrowRight" onClick={() => void next('skip')}>
          {t('people.suggest.skip')}
        </Button>
      </div>
      <p className="field-hint">{t('people.suggest.left', { count: items.length })}</p>
    </div>
  )
}
