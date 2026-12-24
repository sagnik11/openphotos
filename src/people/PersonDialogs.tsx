import { useId, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import { isApiError } from '../api/http'
import { useAction } from '../auth/useAction'
import type { ToastInput } from '../hooks/useToast'
import { fold } from '../places/names'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'
import { mergeWithUndo } from './actions'
import { changeList, MAX_NAME, patchPerson, reloadPeople, removePerson, usePeople } from './api'
import { FacePicture } from './FacePicture'
import type { Person } from './types'
import './people.css'

type Toast = (toast: ToastInput) => void

/** People offered under a name field. */
const OFFERED = 5

/** A person as an option of a list: picture, name and number of photos. */
export function PersonLine({ person }: { person: Person }) {
  const { t } = useTranslation()
  return (
    <>
      <FacePicture faceId={person.coverFaceId} className="face-picture--small" />
      <span className="person-line__name">{person.name ?? t('people.unnamed')}</span>
      <span className="person-line__count">{t('library.photoCount', { count: person.count })}</span>
    </>
  )
}

type NameProps = {
  person: Person
  setToast: Toast
  onClose: () => void
  onNamed: (name: string) => void
  /** The person is now part of this one. */
  onMerged: (into: Person) => void
}

/** Names a person. Somebody who has the name already is offered to merge with, while typing and when it is saved. */
export function NameDialog({ person, setToast, onClose, onNamed, onMerged }: NameProps) {
  const { t } = useTranslation()
  const act = useAction()
  const { people } = usePeople()
  const [name, setName] = useState(person.name ?? '')
  const [error, setError] = useState<string | undefined>()
  const [same, setSame] = useState<Person | null>(null)
  const wanted = name.trim()
  const others = (people ?? []).filter((p) => p.id !== person.id && p.name)
  const offered = wanted && fold(wanted) !== fold(person.name ?? '') ? others.filter((p) => fold(p.name!).includes(fold(wanted))).slice(0, OFFERED) : []

  const save = async (e: FormEvent) => {
    e.preventDefault()
    if (act.pending) return
    if (!wanted) return setError(t('people.name.required'))
    if (wanted === person.name) return onClose()
    let taken: Person | null = null
    const saved = await act.run(async () => {
      try {
        await patchPerson(person.id, { name: wanted })
      } catch (caught) {
        if (!isApiError(caught) || caught.code !== 'name_taken') throw caught
        const id = caught.detail.personId
        taken = others.find((p) => p.id === id) ?? (typeof id === 'string' ? { id, name: wanted, count: 0, coverFaceId: null, hidden: false } : null)
        if (!taken) throw caught
      }
    })
    if (!saved) return
    if (taken) return setSame(taken)
    changeList((all) => all.map((p) => (p.id === person.id ? { ...p, name: wanted } : p)))
    void reloadPeople()
    onNamed(wanted)
    onClose()
  }
  const merge = async (into: Person) => {
    // The one with the name stays.
    if (!(await act.run(() => mergeWithUndo(into, [person], setToast), 'merge'))) return
    onMerged(into)
    onClose()
  }

  return (
    <Dialog open onClose={onClose} labelledBy="person-name-title" className="album-dialog">
      {same ? (
        <>
          <h2 id="person-name-title">{t('people.name.sameTitle', { name: same.name })}</h2>
          <div className="person-pair">
            <FacePicture faceId={person.coverFaceId} />
            <FacePicture faceId={same.coverFaceId} />
          </div>
          <p>{t('people.name.sameBody', { name: same.name })}</p>
          <Failure act={act} />
          <div className="dialog-actions ml-stop__actions">
            <Button variant="ghost" disabled={act.pending} onClick={() => setSame(null)}>
              {t('people.name.other')}
            </Button>
            <Button variant="primary" onClick={() => void merge(same)} {...act.button('merge')} busyText={t('people.merge.busy')} autoFocus>
              {t('people.name.sameYes')}
            </Button>
          </div>
        </>
      ) : (
        <form onSubmit={(e) => void save(e)} noValidate>
          <h2 id="person-name-title">{person.name ? t('people.name.renameTitle', { name: person.name }) : t('people.name.title')}</h2>
          <TextField
            label={t('people.name.label')}
            hint={t('people.name.hint')}
            value={name}
            maxLength={MAX_NAME}
            error={error}
            autoCapitalize="words"
            autoComplete="off"
            onChange={(e) => {
              setName(e.target.value)
              setError(undefined)
            }}
          />
          {/* Its room is there from the start, so the buttons stay where they are. */}
          <div className="person-offers">
            {offered.length > 0 && <p className="field-hint">{t('people.name.existing')}</p>}
            <ul role="list">
              {offered.map((p) => (
                <li key={p.id}>
                  <button type="button" className="person-line" disabled={act.pending} onClick={() => setSame(p)}>
                    <PersonLine person={p} />
                  </button>
                </li>
              ))}
            </ul>
          </div>
          <Failure act={act} />
          <div className="dialog-actions">
            <Button variant="ghost" onClick={onClose}>
              {t('action.cancel')}
            </Button>
            <Button type="submit" variant="primary" busy={act.pending} busyText={t('busy.saving')}>
              {t('action.save')}
            </Button>
          </div>
        </form>
      )}
    </Dialog>
  )
}

export function Failure({ act }: { act: ReturnType<typeof useAction> }) {
  return (
    act.error && (
      <p className="field-error" role="alert">
        {act.error}
      </p>
    )
  )
}

/** Asks which of several people the others become part of: the name and the cover that stay. */
export function MergeDialog({ people, setToast, onClose, onMerged }: { people: Person[]; setToast: Toast; onClose: () => void; onMerged: (into: Person) => void }) {
  const { t } = useTranslation()
  const act = useAction()
  const group = useId()
  const [into, setInto] = useState(() => (people.find((p) => p.name) ?? people.reduce((a, b) => (b.count > a.count ? b : a))).id)
  const target = people.find((p) => p.id === into)!
  const merge = async () => {
    const sources = people.filter((p) => p !== target)
    if (!(await act.run(() => mergeWithUndo(target, sources, setToast)))) return
    onMerged(target)
    onClose()
  }
  return (
    <Dialog open onClose={onClose} labelledBy="person-merge-title" className="album-dialog">
      <h2 id="person-merge-title">{t('people.merge.title', { count: people.length })}</h2>
      <p>{t('people.merge.tip')}</p>
      <fieldset className="person-choices">
        <legend>{t('people.merge.keep')}</legend>
        {people.map((p) => (
          <label key={p.id} className="person-line">
            <input type="radio" name={group} checked={p.id === into} disabled={act.pending} onChange={() => setInto(p.id)} />
            <PersonLine person={p} />
          </label>
        ))}
      </fieldset>
      <Failure act={act} />
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose} disabled={act.pending}>
          {t('action.cancel')}
        </Button>
        <Button variant="primary" onClick={() => void merge()} busy={act.pending} busyText={t('people.merge.busy')}>
          {t('people.merge.action')}
        </Button>
      </div>
    </Dialog>
  )
}

type PickProps = {
  title: string
  hint?: string
  /** People who are not offered. */
  without: readonly string[]
  /** Also somebody new, with the text as the name. */
  onNew?: (name: string | null) => Promise<void>
  onPick: (person: Person) => Promise<void>
  onClose: () => void
}

/** Chooses one of the people, by typing a part of the name. */
export function PickPersonDialog({ title, hint, without, onNew, onPick, onClose }: PickProps) {
  const { t } = useTranslation()
  const act = useAction()
  const { people, status } = usePeople()
  const [text, setText] = useState('')
  const wanted = text.trim()
  const shown = (people ?? []).filter((p) => !without.includes(p.id) && (!wanted || (p.name && fold(p.name).includes(fold(wanted)))))
  const taken = shown.some((p) => fold(p.name ?? '') === fold(wanted))
  const run = async (what: () => Promise<void>, key: string) => {
    if (!act.pending && (await act.run(what, key))) onClose()
  }
  return (
    <Dialog open onClose={onClose} labelledBy="person-pick-title" className="album-dialog">
      <h2 id="person-pick-title">{title}</h2>
      {hint && <p>{hint}</p>}
      <TextField label={t('people.pick.find')} value={text} maxLength={MAX_NAME} autoComplete="off" autoCapitalize="words" onChange={(e) => setText(e.target.value)} />
      <ul role="list" className="person-pick">
        {shown.map((p) => (
          <li key={p.id}>
            <button type="button" className="person-line" disabled={act.pending} onClick={() => void run(() => onPick(p), p.id)}>
              <PersonLine person={p} />
            </button>
          </li>
        ))}
        {shown.length === 0 && (
          <li className="facet-group__empty" role="status">
            {status === 'loading' ? t('status.loading') : t('people.pick.none')}
          </li>
        )}
      </ul>
      <Failure act={act} />
      <div className="dialog-actions ml-stop__actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        {onNew && !(wanted && taken) && (
          <Button variant="primary" onClick={() => void run(() => onNew(wanted || null), 'new')} {...act.button('new')} busyText={t('busy.saving')}>
            {wanted ? t('people.pick.newNamed', { name: wanted }) : t('people.pick.new')}
          </Button>
        )}
      </div>
    </Dialog>
  )
}

/** Forgets the group. The photos stay, and the same group does not form again. */
export function RemovePersonDialog({ person, onClose, onRemoved }: { person: Person; onClose: () => void; onRemoved: () => void }) {
  const { t } = useTranslation()
  const act = useAction()
  const remove = async () => {
    if (!(await act.run(() => removePerson(person.id).then(() => {})))) return
    changeList((all) => all.filter((p) => p.id !== person.id))
    void reloadPeople()
    onRemoved()
  }
  return (
    <Dialog open onClose={onClose} labelledBy="person-remove-title" className="album-dialog">
      <h2 id="person-remove-title">{person.name ? t('people.remove.title', { name: person.name }) : t('people.remove.titleUnnamed')}</h2>
      <p>{t('people.remove.body')}</p>
      <Failure act={act} />
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button variant="danger" onClick={() => void remove()} busy={act.pending} busyText={t('busy.deleting')}>
          {t('people.remove.action')}
        </Button>
      </div>
    </Dialog>
  )
}
