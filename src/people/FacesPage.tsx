/** "Review faces" (`/people/:id/faces`): the faces of one person, to take out or move those that are somebody else. */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useParams } from 'react-router'
import '../i18n/ml'
import { Icon } from '../components/Icon'
import { useAction } from '../auth/useAction'
import type { ToastInput } from '../hooks/useToast'
import { useShortcuts } from '../keys/useShortcuts'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Loading, LoadFailed } from '../ui/Loading'
import { getFaces, moveFaces, notAFace, patchPerson, reloadPeople, usePerson } from './api'
import { facePicture } from './picture'
import { PeopleGate } from './PeoplePage'
import { Failure, PickPersonDialog } from './PersonDialogs'
import type { Face } from './types'
import './people.css'

type Props = { setToast: (toast: ToastInput) => void }

export function FacesPage({ setToast }: Props) {
  const { t } = useTranslation()
  const { personId = '' } = useParams()
  return (
    <section className="content people-page">
      <Link className="back-link" to={`/people/${encodeURIComponent(personId)}`}>
        {t('people.faces.back')}
      </Link>
      <PeopleGate>
        <Faces key={personId} id={personId} setToast={setToast} />
      </PeopleGate>
    </section>
  )
}

function Faces({ id, setToast }: Props & { id: string }) {
  const { t } = useTranslation()
  const { person, status } = usePerson(id)
  const [faces, setFaces] = useState<Face[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [dialog, setDialog] = useState<'move' | 'notFace' | null>(null)
  const act = useAction()
  const page = useRef<AbortController | null>(null)

  const load = useCallback(
    (from: string | null) => {
      page.current?.abort()
      const abort = (page.current = new AbortController())
      setLoading(true)
      setFailed(false)
      getFaces(id, from, abort.signal).then(
        (answer) => {
          setFaces((now) => {
            const kept = from ? now : []
            const known = new Set(kept.map((f) => f.id))
            return [...kept, ...answer.items.filter((f) => !known.has(f.id))]
          })
          setCursor(answer.nextCursor)
          setLoading(false)
        },
        () => {
          if (abort.signal.aborted) return
          setFailed(true)
          setLoading(false)
        },
      )
    },
    [id],
  )
  useEffect(() => {
    load(null)
    return () => page.current?.abort()
  }, [load])

  const chosen = faces.filter((f) => selected.has(f.id))
  const clear = () => setSelected(new Set())
  useShortcuts({ clearSelection: () => (selected.size ? clear() : false) })

  /** Takes faces out of the grid at once; what they were comes back when the server says no. */
  const take = (gone: Face[], send: () => Promise<unknown>, done?: () => void) => {
    const ids = new Set(gone.map((f) => f.id))
    const before = faces
    setFaces((now) => now.filter((f) => !ids.has(f.id)))
    clear()
    return send().then(
      () => {
        void reloadPeople()
        done?.()
      },
      () => {
        setFaces((now) => [...before.filter((f) => ids.has(f.id) || now.some((n) => n.id === f.id)), ...now.filter((n) => !before.some((f) => f.id === n.id))])
        setToast(t('people.notSaved'))
      },
    )
  }
  const notThem = () => {
    if (!chosen.length) return
    const ids = chosen.map((f) => f.id)
    void take(
      chosen,
      () => moveFaces(ids, { personId: null }),
      () =>
        setToast({
          message: t('people.faces.takenOut', { count: ids.length }),
          action: {
            label: t('action.undo'),
            onAction: () =>
              void moveFaces(ids, { personId: id }).then(
                () => {
                  void reloadPeople()
                  load(null)
                },
                () => setToast(t('people.notSaved')),
              ),
          },
        }),
    )
  }
  const cover = async () => {
    if (chosen.length !== 1) return
    if (!(await act.run(() => patchPerson(id, { coverFaceId: chosen[0]!.id }).then(() => {}), 'cover'))) return
    void reloadPeople()
    clear()
    setToast(t('people.faces.coverSet'))
  }

  if (status === 'missing') {
    return (
      <div className="empty" role="status">
        <Icon name="user" />
        <h1>{t('people.gone.title')}</h1>
        <p>{t('people.gone.body')}</p>
      </div>
    )
  }
  const name = person?.name
  return (
    <>
      <h1>{name ? t('people.faces.title', { name }) : t('people.faces.titleUnnamed')}</h1>
      <p className="panel-lead">{t('people.faces.lead')}</p>
      <div className="people-tools people-tools--sticky" role="toolbar" aria-label={t('people.faces.toolbar')}>
        <span role="status">{t('people.faces.count', { count: chosen.length })}</span>
        <Button aria-disabled={!chosen.length} onClick={() => chosen.length && setDialog('move')}>
          {t('people.faces.move')}
        </Button>
        <Button aria-disabled={!chosen.length} onClick={notThem}>
          {t('people.faces.notThem')}
        </Button>
        <Button aria-disabled={!chosen.length} onClick={() => chosen.length && setDialog('notFace')}>
          {t('people.faces.notFace')}
        </Button>
        <Button aria-disabled={chosen.length !== 1} onClick={() => void cover()} {...act.button('cover')}>
          {t('people.faces.cover')}
        </Button>
      </div>
      <Failure act={act} />
      {faces.length > 0 ? (
        <ul className="faces-grid" role="list">
          {faces.map((face, i) => (
            <li key={face.id}>
              <label className="face-tile">
                <img src={facePicture(face.id)} alt="" loading="lazy" decoding="async" draggable={false} />
                <input
                  type="checkbox"
                  aria-label={t('people.faces.select', { number: i + 1 })}
                  checked={selected.has(face.id)}
                  onChange={() =>
                    setSelected((s) => {
                      const next = new Set(s)
                      if (!next.delete(face.id)) next.add(face.id)
                      return next
                    })
                  }
                />
              </label>
            </li>
          ))}
        </ul>
      ) : (
        !loading &&
        !failed &&
        !cursor && (
          <div className="empty" role="status">
            <Icon name="user" />
            <h2>{t('people.faces.none')}</h2>
          </div>
        )
      )}
      {failed ? (
        <LoadFailed inline={faces.length > 0} message={t('people.faces.failed')} onRetry={() => load(faces.length ? cursor : null)} />
      ) : loading && faces.length === 0 ? (
        <Loading shape="cards" label={t('people.faces.loading')} />
      ) : (
        cursor && (
          <div className="people-more">
            <Button busy={loading} busyText={t('people.faces.loading')} onClick={() => load(cursor)}>
              {t('people.faces.more')}
            </Button>
          </div>
        )
      )}
      {dialog === 'move' && (
        <PickPersonDialog
          title={t('people.faces.moveTitle', { count: chosen.length })}
          without={[id]}
          onClose={() => setDialog(null)}
          onPick={async (to) => {
            const ids = chosen.map((f) => f.id)
            await moveFaces(ids, { personId: to.id })
            void take(chosen, () => Promise.resolve())
            setToast(to.name ? t('people.faces.moved', { count: ids.length, name: to.name }) : t('people.faces.movedUnnamed', { count: ids.length }))
          }}
          onNew={async (newName) => {
            const ids = chosen.map((f) => f.id)
            await moveFaces(ids, { newPerson: newName })
            void take(chosen, () => Promise.resolve())
            setToast(newName ? t('people.faces.moved', { count: ids.length, name: newName }) : t('people.faces.movedUnnamed', { count: ids.length }))
          }}
        />
      )}
      {dialog === 'notFace' && (
        <Dialog open onClose={() => setDialog(null)} labelledBy="not-face-title" className="album-dialog">
          <h2 id="not-face-title">{t('people.faces.notFaceTitle', { count: chosen.length })}</h2>
          <p>{t('people.faces.notFaceBody')}</p>
          <div className="dialog-actions">
            <Button variant="ghost" onClick={() => setDialog(null)}>
              {t('action.cancel')}
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                setDialog(null)
                void take(chosen, () => Promise.all(chosen.map((f) => notAFace(f.id))))
              }}
            >
              {t('people.faces.notFace')}
            </Button>
          </div>
        </Dialog>
      )}
    </>
  )
}
