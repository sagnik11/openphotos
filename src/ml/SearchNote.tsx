import { useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import type { Photo } from '../types'
import { errorText } from '../auth/errors'
import { Button } from '../ui/Button'
import { useDelayed } from '../ui/useDelayed'
import { refreshMl } from './api'
import { useMl } from './state'
import type { MlWork } from './types'
import type { Search } from './useSearch'
import './ml.css'

/** While photos are still being looked at, how far that is gets asked for this often. */
const PROGRESS_MS = 15_000
const READING: readonly MlWork[] = ['waiting', 'preparing', 'indexing']

/** The line above what a search by description found: that it is under way, how much it could look at, or what went wrong. */
export function SearchNote({ search, like }: { search: Search; like?: Photo }) {
  const { t } = useTranslation()
  const { found, asking, error, again } = search
  const slow = useDelayed(asking)
  const features = useMl().answer
  const ml = features?.search
  const written = features?.text
  const answer = found?.answer
  const unfinished = !!answer && (!answer.ready || answer.indexed < answer.total)
  // A search for text: some of it has not been read yet.
  const reading = !like && !!written && READING.includes(written.state) && written.done < written.total
  const working = (unfinished && ml?.state !== 'idle') || (!!answer && reading)
  useEffect(() => {
    if (!working) return
    const timer = setInterval(() => {
      if (document.visibilityState !== 'hidden') refreshMl().catch(() => {})
    }, PROGRESS_MS)
    return () => clearInterval(timer)
  }, [working])

  const done = Math.max(answer?.indexed ?? 0, ml?.done ?? 0)
  const moreText = !like && !!found && !!written && written.done > found.textsRead
  const more = (unfinished && done > (answer?.indexed ?? 0)) || moreText
  // A small text and no jump: the line has its height from the first letter on.
  let text: string
  if (slow) text = t('search.looking')
  else if (error) text = error.status === 429 ? errorText(t, error) : t('ml.search.failed')
  else if (!answer) text = t('ml.search.hint')
  else if (!answer.ready) text = t('ml.search.notReady')
  else if (unfinished && ml && (ml.state === 'paused' || ml.state === 'needs_ok')) text = t('ml.search.paused', { done, total: answer.total })
  else if (unfinished) text = t('ml.search.unfinished', { done, total: answer.total })
  else if (reading) text = t('ml.search.reading', { done: written.done, total: written.total })
  else text = like ? t('ml.search.like', { name: like.name }) : t('ml.search.order')

  return (
    <div className="search-note__line">
      {like?.url && <img src={like.url} alt="" />}
      <p role="status">
        {slow && <span className="spinner" aria-hidden="true" />}
        <span>{text}</span>
      </p>
      {!asking && (error || more || (answer && !answer.ready)) && (
        <Button variant="ghost" onClick={again}>
          {error ? t('error.retry') : t('ml.search.again')}
        </Button>
      )}
    </div>
  )
}
