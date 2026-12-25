/** One suggested tag (`/tags/suggested/:word`): the photos it may fit. The user unticks the wrong ones and adds the tag to the rest. */
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams } from 'react-router'
import '../i18n/tags'
import { isApiError } from '../api/http'
import { useAction } from '../auth/useAction'
import { Icon } from '../components/Icon'
import type { ToastInput } from '../hooks/useToast'
import { rowToPhoto } from '../store/rows'
import { fetchRows } from '../timeline/indexLoader'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { answerWord, nameOf, NOT_READY_MS, suggestedPhotos, type SuggestedPhotos } from './suggested'
import './tags.css'

/** So many are looked through at a time; the next ones come when these are answered. */
const AT_ONCE = 100

type Props = { setToast: (toast: ToastInput) => void }
type Found = { answer: SuggestedPhotos; photos: Photo[] }

export function SuggestedPage({ setToast }: Props) {
  const { t } = useTranslation()
  const { word = '' } = useParams()
  return (
    <section className="content">
      <Link className="back-link" to="/tags">
        {t('tags.suggest.back')}
      </Link>
      <Review key={word} word={word} setToast={setToast} />
    </section>
  )
}

function Review({ word, setToast }: Props & { word: string }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const act = useAction()
  const [found, setFound] = useState<Found | null>(null)
  const [failed, setFailed] = useState<'gone' | 'failed' | null>(null)
  const [unticked, setUnticked] = useState<ReadonlySet<string>>(new Set())
  /** Goes up to ask again. */
  const [round, setRound] = useState(0)
  const heading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let tries = 0
    async function ask() {
      try {
        const answer = await suggestedPhotos(word, AT_ONCE, abort.signal)
        const rows = answer.assetIds.length ? (await fetchRows(answer.assetIds)).items : []
        if (abort.signal.aborted) return
        // In the order of the server, the likeliest first. Those that went away since are left out.
        const byId = new Map(rows.map((row) => [row.id, row]))
        const photos = answer.assetIds.flatMap((id) => (byId.has(id) ? [rowToPhoto(byId.get(id)!)] : []))
        setFound({ answer, photos })
        // What is there can be answered already, and must not change meanwhile.
        const wait = answer.state === 'loading' && photos.length === 0 ? NOT_READY_MS[tries++] : undefined
        if (wait) timer = setTimeout(() => void ask(), wait)
      } catch (error) {
        if (!abort.signal.aborted) setFailed(isApiError(error) && error.status === 404 ? 'gone' : 'failed')
      }
    }
    void ask()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [word, round])

  // The next photos: the button that brought them is gone.
  useEffect(() => {
    if (round > 0 && found) heading.current?.focus()
  }, [round, found])

  const again = () => {
    setFailed(null)
    setFound(null)
    setUnticked(new Set())
    setRound((n) => n + 1)
  }

  if (failed === 'gone') return <Nothing title={t('tags.suggest.gone')} />
  if (failed) return <LoadFailed message={t('tags.suggest.photosFailed')} onRetry={again} />
  if (!found) return <Loading shape="grid" label={t('tags.suggest.photosLoading')} />
  const { answer, photos } = found
  const name = nameOf(t, answer)
  if (answer.state === 'off') return <Nothing title={t('tags.suggest.searchOff')} />
  if (photos.length === 0) {
    return answer.state === 'loading' ? <Loading shape="grid" label={t('tags.suggest.notReady')} /> : <Nothing title={t('tags.suggest.noPhotos', { name })} />
  }

  const yes = photos.filter((photo) => !unticked.has(photo.id)).map((photo) => photo.id)
  const save = async () => {
    if (!(await act.run(() => answerWord(answer.word, name, { yes, no: [...unticked] }).then(() => {})))) return
    setToast(yes.length ? t('tags.suggest.done', { name, count: yes.length }) : t('tags.suggest.doneNone', { name }))
    if (answer.count > photos.length || answer.state === 'loading') again()
    else void navigate('/tags')
  }
  const toggle = (id: string) =>
    setUnticked((now) => {
      const next = new Set(now)
      if (!next.delete(id)) next.add(id)
      return next
    })

  return (
    <>
      <h1 ref={heading} tabIndex={-1}>
        {t('tags.suggest.pageTitle', { name })}
      </h1>
      <p className="panel-lead">{t('tags.suggest.pageLead', { name })}</p>
      {answer.count > photos.length && <p className="field-hint">{t('tags.suggest.first', { shown: photos.length, count: answer.count })}</p>}
      <div className="suggested-tools" role="toolbar" aria-label={t('tags.suggest.toolbar')}>
        <span role="status">{t('tags.suggest.ticked', { count: yes.length, total: photos.length })}</span>
        <Button variant="ghost" disabled={act.pending} onClick={() => setUnticked(new Set(yes.length ? photos.map((photo) => photo.id) : []))}>
          {yes.length ? t('tags.suggest.untickAll') : t('tags.suggest.tickAll')}
        </Button>
        <Button variant="primary" busy={act.pending} busyText={t('busy.saving')} onClick={() => void save()}>
          {yes.length ? t('tags.suggest.apply', { name }) : t('tags.suggest.applyNone')}
        </Button>
      </div>
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <ul className="suggested-grid" role="list">
        {photos.map((photo) => (
          <li key={photo.id}>
            <label className="suggested-tile">
              <img src={photo.server?.thumbMediumUrl ?? photo.url} alt="" loading="lazy" decoding="async" draggable={false} />
              <input type="checkbox" aria-label={photo.name} checked={!unticked.has(photo.id)} disabled={act.pending} onChange={() => toggle(photo.id)} />
            </label>
          </li>
        ))}
      </ul>
    </>
  )
}

function Nothing({ title }: { title: string }) {
  return (
    <div className="empty" role="status">
      <Icon name="tag" />
      <h1>{title}</h1>
    </div>
  )
}
