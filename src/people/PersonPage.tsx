/** One person (`/people/:id`): who it is and what can be done about it, over the photos they are in. */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams } from 'react-router'
import '../i18n/ml'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { useShortcuts } from '../keys/useShortcuts'
import { LibraryPage, type LibraryContext } from '../pages/LibraryPage'
import { formatDates } from '../places/names'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { hidePeople, mergeWithUndo, showPerson } from './actions'
import { reloadPeople, usePerson } from './api'
import { FacePicture } from './FacePicture'
import { PeopleGate } from './PeoplePage'
import { NameDialog, PickPersonDialog, RemovePersonDialog } from './PersonDialogs'
import './people.css'

export function PersonPage(props: LibraryContext) {
  const { personId = '' } = useParams()
  if (props.store.mode !== 'server') return <NotFound />
  return <PersonGate key={personId} id={personId} {...props} />
}

/** Where a person cannot be shown: the reason, in the frame of a page. */
function PersonGate({ id, ...ctx }: LibraryContext & { id: string }) {
  const { t } = useTranslation()
  const state = usePerson(id)
  const { person, status, reload } = state
  if (person) return <PersonView {...state} person={person} ctx={ctx} />
  return (
    <section className="content">
      <Link className="back-link" to="/people">
        {t('people.back')}
      </Link>
      <PeopleGate>
        {status === 'loading' ? (
          <Loading shape="page" label={t('people.loadingOne')} />
        ) : status === 'failed' ? (
          <LoadFailed message={t('people.failed')} onRetry={reload} />
        ) : (
          <div className="empty" role="status">
            <Icon name="people" />
            <h1>{t('people.gone.title')}</h1>
            <p>{t('people.gone.body')}</p>
          </div>
        )}
      </PeopleGate>
    </section>
  )
}

type ViewProps = Omit<ReturnType<typeof usePerson>, 'person'> & { person: NonNullable<ReturnType<typeof usePerson>['person']>; ctx: LibraryContext }

function PersonView({ person, reload, change, ctx }: ViewProps) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { setToast } = ctx
  const [dialog, setDialog] = useState<'name' | 'merge' | 'remove' | null>(null)
  const title = person.name ?? t('people.unnamedPerson')
  const dates = formatDates(person.firstTakenAt ?? null, person.lastTakenAt ?? null)
  useShortcuts({ personRename: () => setDialog('name') }, dialog === null)
  /** This person is now part of another; Undo brings the page back. */
  const goTo = (id: string) => void navigate(`/people/${encodeURIComponent(id)}`, { replace: true })

  const header = (
    <>
      <header className="person-header">
        <FacePicture faceId={person.coverFaceId} className="face-picture--large" />
        <div className="person-header__text">
          <Link className="back-link" to="/people">
            {t('people.back')}
          </Link>
          <h1>
            {title} <span className="badge people-badge">{t('ml.account.experimental')}</span>
          </h1>
          <p className="person-header__facts">
            {t('library.photoCount', { count: person.count })}
            {dates && <span>{dates}</span>}
            {person.hidden && <span>{t('people.isHidden')}</span>}
          </p>
          <div className="album-tools">
            <Button aria-keyshortcuts="F2" onClick={() => setDialog('name')}>
              {person.name ? t('people.name.rename') : t('people.name.add')}
            </Button>
            <Link className="btn btn--secondary" to={`/people/${encodeURIComponent(person.id)}/faces`}>
              {t('people.faces.review')}
            </Link>
            <Button variant="ghost" onClick={() => setDialog('merge')}>
              {t('people.merge.with')}
            </Button>
            {person.hidden ? (
              <Button variant="ghost" onClick={() => showPerson(person, setToast, (hidden) => change({ hidden }))}>
                {t('people.show')}
              </Button>
            ) : (
              <Button variant="ghost" onClick={() => hidePeople([person], setToast, (hidden) => change({ hidden }))}>
                {t('people.hide')}
              </Button>
            )}
            <Button variant="ghost" onClick={() => setDialog('remove')}>
              {t('people.remove.action')}
            </Button>
          </div>
        </div>
      </header>
      {dialog === 'name' && (
        <NameDialog
          person={person}
          setToast={setToast}
          onClose={() => setDialog(null)}
          onNamed={(name) => {
            change({ name })
            reload()
            setToast(t('people.name.saved', { name }))
          }}
          onMerged={(into) => goTo(into.id)}
        />
      )}
      {dialog === 'merge' && (
        <PickPersonDialog
          title={t('people.merge.withTitle', { name: title })}
          hint={t('people.merge.tip')}
          without={[person.id]}
          onClose={() => setDialog(null)}
          onPick={async (other) => {
            // A name stays; between two names (or none) it is this page's person.
            const [into, from] = !person.name && other.name ? [other, person] : [person, other]
            await mergeWithUndo(into, [from], setToast, reload)
            if (into === person) reload()
            else goTo(into.id)
          }}
        />
      )}
      {dialog === 'remove' && (
        <RemovePersonDialog
          person={person}
          onClose={() => setDialog(null)}
          onRemoved={() => {
            setToast(t('people.remove.done'))
            void reloadPeople()
            void navigate('/people', { replace: true })
          }}
        />
      )}
    </>
  )

  // Another number of photos (a merge, faces moved): the list is asked for again.
  return <LibraryPage key={person.count} {...ctx} view="people" place={{ id: person.id, title, header, person: true }} />
}
