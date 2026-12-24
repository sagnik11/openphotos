/** People (docs/design/search-and-people.md, section 8): everybody found in the user's photos, suggestions, and who is hidden. */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useSearchParams } from 'react-router'
import '../i18n/ml'
import { Icon } from '../components/Icon'
import type { ToastInput } from '../hooks/useToast'
import { useShortcuts } from '../keys/useShortcuts'
import { refreshMl, useMlProgress } from '../ml/api'
import { mlState, useMl } from '../ml/state'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Loading, LoadFailed } from '../ui/Loading'
import { onReturnFocus, returnFocus } from '../ui/returnFocus'
import { reloadPeople, usePeople } from './api'
import { hidePeople, showPerson } from './actions'
import { FacePicture } from './FacePicture'
import { MergeDialog, NameDialog } from './PersonDialogs'
import { Suggestions } from './Suggestions'
import type { Person } from './types'
import './people.css'

const PROGRESS_MS = 10_000
const TABS = ['people', 'suggestions', 'hidden'] as const
type Tab = (typeof TABS)[number]

type Props = { setToast: (toast: ToastInput) => void }

export function PeoplePage({ setToast }: Props) {
  const { t } = useTranslation()
  const [params] = useSearchParams()
  const asked = params.get('tab')
  const tab: Tab = TABS.find((name) => name === asked) ?? 'people'
  return (
    <section className="content people-page">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1>
            {t('people.title')} <span className="badge people-badge">{t('ml.account.experimental')}</span>
          </h1>
        </div>
      </div>
      <PeopleGate>
        <nav className="people-tabs" aria-label={t('people.tabs.label')}>
          {TABS.map((name) => (
            <Link key={name} to={name === 'people' ? '/people' : `/people?tab=${name}`} replace aria-current={name === tab ? 'page' : undefined}>
              {t(`people.tabs.${name}`)}
            </Link>
          ))}
        </nav>
        {tab === 'suggestions' ? <Suggestions setToast={setToast} /> : <Groups key={tab} hidden={tab === 'hidden'} setToast={setToast} />}
      </PeopleGate>
    </section>
  )
}

/** The pages of people, or why there are none: the server has not got it, or it is turned off. */
export function PeopleGate({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  const { status, answer } = useMl()
  // There are no pictures of the library to wait for here.
  useEffect(() => {
    if (mlState.get().status === 'unknown') refreshMl().catch(mlState.failed)
  }, [])
  useMlProgress(PROGRESS_MS)
  if (status === 'unknown') return <Loading shape="cards" label={t('people.loading')} />
  if (status === 'failed') return <LoadFailed message={t('people.failed')} onRetry={() => void refreshMl().catch(() => {})} />
  if (!answer?.people.available) return <Empty title={t('people.absent.title')} body={t('people.absent.body')} />
  const { people } = answer
  if (people.on === false || !people.onForMe || people.state === 'off') {
    return (
      <Empty title={t('people.off.title')} body={people.on === null && people.onForMe ? t('people.off.bodyServer') : t('people.off.body')}>
        <Link className="btn btn--secondary" to="/account">
          {t('people.off.account')}
        </Link>
      </Empty>
    )
  }
  return children
}

function Empty({ title, body, children }: { title: string; body?: string; children?: ReactNode }) {
  return (
    <div className="empty" role="status">
      <Icon name="people" />
      <h2>{title}</h2>
      {body && <p>{body}</p>}
      {children}
    </div>
  )
}

type Dialog = { kind: 'name'; person: Person } | { kind: 'merge'; people: Person[] } | null

function Groups({ hidden, setToast }: Props & { hidden: boolean }) {
  const { t } = useTranslation()
  const { people: all, status } = usePeople()
  const work = useMl().answer!.people
  const [selecting, setSelecting] = useState(false)
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [dialog, setDialog] = useState<Dialog>(null)
  const working = work.state !== 'idle' && work.done < work.total

  // More photos looked at: maybe more people.
  const { done } = work
  const [before, setBefore] = useState(done)
  if (before !== done) setBefore(done)
  useEffect(() => {
    if (all) void reloadPeople()
    // Only when the count moves; the first list is `usePeople`'s.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [done])

  const people = (all ?? []).filter((p) => p.hidden === hidden)
  const chosen = people.filter((p) => selected.has(p.id))
  // What had focus often goes (a button that did its work, a card that is hidden): it is then on the person it was
  // about, or on the one who took their place.
  const at = useRef({ id: '', index: 0 })
  const owed = useRef(false)
  const about = (person: Person | undefined) => {
    at.current = { id: person?.id ?? '', index: person ? people.indexOf(person) : 0 }
    owed.current = true
  }
  useEffect(
    () =>
      onReturnFocus(() => {
        const all = [...document.querySelectorAll<HTMLElement>('.people-grid > li')]
        const card = all.find((li) => li.dataset.person === at.current.id) ?? all[Math.min(at.current.index, all.length - 1)]
        const target = card?.querySelector<HTMLElement>('a, input')
        target?.focus({ preventScroll: true })
        return !!target
      }),
    [],
  )
  useEffect(() => {
    if (!owed.current) return
    owed.current = false
    returnFocus()
  })
  const stop = () => {
    about(chosen[0])
    setSelecting(false)
    setSelected(new Set())
  }
  const merge = () => {
    if (chosen.length < 2) return false
    about(chosen[0])
    setDialog({ kind: 'merge', people: chosen })
  }
  const focused = () => people.find((p) => p.id === document.activeElement?.closest<HTMLElement>('[data-person]')?.dataset.person)
  useShortcuts({
    personMerge: merge,
    personRename: () => {
      const person = focused()
      if (!person) return false
      about(person)
      setDialog({ kind: 'name', person })
    },
    clearSelection: () => (selecting ? stop() : false),
  })

  const progress = working && (
    <p className="processing-line">
      <span role="status">{t('people.working', { state: work.state === 'paused' || work.state === 'needs_ok' ? 'paused' : 'other' })}</span>
      <progress value={work.done} max={work.total} aria-label={t('ml.account.progressLabel')} />
      <span>{t('ml.account.progress', { done: work.done, total: work.total })}</span>
    </p>
  )

  if (!all) {
    return status === 'failed' ? <LoadFailed message={t('people.failed')} onRetry={() => void reloadPeople()} /> : <Loading shape="cards" label={t('people.loading')} />
  }
  if (people.length === 0) {
    return (
      <>
        {progress}
        {hidden ? (
          <Empty title={t('people.none.hidden')} body={t('people.none.hiddenBody')} />
        ) : working ? (
          <Empty title={t('people.none.working')} body={t('people.none.workingBody')} />
        ) : (
          <Empty title={t('people.none.title')} body={t('people.none.body')} />
        )}
      </>
    )
  }

  const toggle = (id: string) =>
    setSelected((s) => {
      const next = new Set(s)
      if (!next.delete(id)) next.add(id)
      return next
    })

  return (
    <>
      {progress}
      {!hidden && (
        <div className="people-tools" role="toolbar" aria-label={t('people.select.toolbar')}>
          {selecting ? (
            <>
              <span role="status">{t('people.select.count', { count: chosen.length })}</span>
              <Button variant="primary" aria-disabled={chosen.length < 2} aria-keyshortcuts="M" onClick={merge}>
                {t('people.merge.action')}
              </Button>
              <Button
                aria-disabled={chosen.length === 0}
                onClick={() => {
                  if (!chosen.length) return
                  hidePeople(chosen, setToast)
                  stop()
                }}
              >
                {t('people.hide')}
              </Button>
              <Button variant="ghost" onClick={stop}>
                {t('people.select.done')}
              </Button>
            </>
          ) : (
            <Button 
              onClick={() => {
                about(undefined)
                setSelecting(true)
              }}
            >{t('people.select.start')}</Button>
          )}
        </div>
      )}
      <ul className="people-grid" role="list">
        {people.map((person) => (
          <li key={person.id} data-person={person.id} className={cx(selected.has(person.id) && 'is-selected')}>
            <PersonCard
              person={person}
              selected={selecting ? selected.has(person.id) : null}
              onToggle={() => toggle(person.id)}
              onName={() => {
                about(person)
                setDialog({ kind: 'name', person })
              }}
              onShow={
                hidden
                  ? () => {
                      about(person)
                      showPerson(person, setToast)
                    }
                  : undefined
              }
            />
          </li>
        ))}
      </ul>
      {dialog?.kind === 'name' && (
        <NameDialog
          person={dialog.person}
          setToast={setToast}
          onClose={() => setDialog(null)}
          onNamed={(name) => setToast(t('people.name.saved', { name }))}
          onMerged={() => {}}
        />
      )}
      {dialog?.kind === 'merge' && <MergeDialog people={dialog.people} setToast={setToast} onClose={() => setDialog(null)} onMerged={(into) => {
            stop()
            about(into)
          }} />}
    </>
  )
}

type CardProps = {
  person: Person
  /** Null: not selecting, the card opens the person. */
  selected: boolean | null
  onToggle: () => void
  onName: () => void
  /** Hidden people can be shown again. */
  onShow?: () => void
}

function PersonCard({ person, selected, onToggle, onName, onShow }: CardProps) {
  const { t } = useTranslation()
  const content = (
    <>
      <FacePicture faceId={person.coverFaceId} />
      <span className="person-card__name">{person.name ?? t('people.unnamedPerson')}</span>
      <span className="person-card__count">{t('library.photoCount', { count: person.count })}</span>
    </>
  )
  if (selected !== null) {
    return (
      <label className="person-card">
        <input type="checkbox" checked={selected} onChange={onToggle} />
        {content}
      </label>
    )
  }
  return (
    <>
      <Link className="person-card" to={`/people/${encodeURIComponent(person.id)}`} aria-keyshortcuts="F2">
        {content}
      </Link>
      {onShow ? (
        <Button variant="ghost" onClick={onShow}>
          {t('people.show')}
        </Button>
      ) : (
        !person.name && (
          <Button variant="ghost" onClick={onName}>
            {t('people.name.add')}
          </Button>
        )
      )}
    </>
  )
}
