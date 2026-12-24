/** What is done to people at once, on screen before the server has answered, and undone or put back when it must be. */
import type { ToastInput } from '../hooks/useToast'
import { i18n } from '../i18n'
import { changeList, mergePeople, patchPerson, reloadPeople, undoMerge } from './api'
import type { Person } from './types'

type Toast = (toast: ToastInput) => void

async function setHidden(people: Person[], hidden: boolean): Promise<boolean> {
  const ids = new Set(people.map((p) => p.id))
  changeList((all) => all.map((p) => (ids.has(p.id) ? { ...p, hidden } : p)))
  const results = await Promise.allSettled(people.map((p) => patchPerson(p.id, { hidden })))
  // Also when some did not go through: the list then says which.
  await reloadPeople()
  return results.every((r) => r.status === 'fulfilled')
}

/** Hides people everywhere: the list, the filters and the suggestions. `onChange` hears how it stands. */
export function hidePeople(people: Person[], setToast: Toast, onChange?: (hidden: boolean) => void) {
  onChange?.(true)
  const hiding = setHidden(people, true)
  setToast({
    message: people.length === 1 && people[0]!.name ? i18n.t('people.hidden.one', { name: people[0]!.name }) : i18n.t('people.hidden.many', { count: people.length }),
    action: {
      label: i18n.t('action.undo'),
      onAction: () => {
        onChange?.(false)
        // After the first change has gone through, so the two cannot arrive the wrong way round.
        void hiding.then(() => setHidden(people, false)).then((done) => {
          if (done) return
          onChange?.(true)
          setToast(i18n.t('people.notSaved'))
        })
      },
    },
  })
  void hiding.then((done) => {
    if (done) return
    onChange?.(false)
    setToast(i18n.t('people.notSaved'))
  })
}

export function showPerson(person: Person, setToast: Toast, onChange?: (hidden: boolean) => void) {
  onChange?.(false)
  setToast(person.name ? i18n.t('people.shown.one', { name: person.name }) : i18n.t('people.shown.unnamed'))
  void setHidden([person], false).then((done) => {
    if (done) return
    onChange?.(true)
    setToast(i18n.t('people.notSaved'))
  })
}

/** Merges, and offers Undo for as long as the message shows (the server keeps it for a minute). */
export async function mergeWithUndo(target: Person, sources: Person[], setToast: Toast, onUndone?: () => void) {
  const { undoId } = await mergePeople(
    target.id,
    sources.map((p) => p.id),
  )
  const gone = new Set(sources.map((p) => p.id))
  changeList((all) => all.filter((p) => !gone.has(p.id)).map((p) => (p.id === target.id ? { ...p, count: p.count + sources.reduce((n, s) => n + s.count, 0) } : p)))
  void reloadPeople()
  setToast({
    message: target.name ? i18n.t('people.merge.done', { name: target.name }) : i18n.t('people.merge.doneUnnamed'),
    action: {
      label: i18n.t('action.undo'),
      onAction: () =>
        void undoMerge(undoId).then(
          () => {
            setToast(i18n.t('people.merge.undone'))
            void reloadPeople()
            onUndone?.()
          },
          () => setToast(i18n.t('people.merge.undoFailed')),
        ),
    },
  })
}
