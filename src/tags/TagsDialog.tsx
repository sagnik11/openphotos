import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/tags'
import { useAction } from '../auth/useAction'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Loading, LoadFailed } from '../ui/Loading'
import { applyTags, cleanName, sameName, selectionTags } from './api'
import { TagInput } from './TagInput'
import './tags.css'

type Props = {
  ids: string[]
  onClose: () => void
  /** The tags were saved, on this many photos. */
  onSaved: (message: string) => void
}

/** A tag in the list. `id` null: added here. `was`: how many of the photos have it. */
type Row = { id: string | null; name: string; was: 'all' | 'some' | 'none'; count: number; now: 'all' | 'some' | 'none' }

/**
 * The tags of the selected photos: ticked where all of them have it, half ticked where some have. Ticking puts a tag
 * on all of them, unticking takes it off all; one that stays half ticked stays as it is.
 */
export default function TagsDialog({ ids, onClose, onSaved }: Props) {
  const { t } = useTranslation()
  const act = useAction()
  const [rows, setRows] = useState<Row[] | null>(null)
  const [photos, setPhotos] = useState(ids.length)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  // Typed and not added yet: Save takes it as well.
  const [typed, setTyped] = useState('')
  useEffect(() => {
    const abort = new AbortController()
    selectionTags(ids, abort.signal).then(
      (answer) => {
        setPhotos(answer.photos)
        setRows(
          answer.tags.map(({ id, name, count }) => {
            const was = count >= answer.photos ? 'all' : 'some'
            return { id, name, count, was, now: was }
          }),
        )
      },
      () => !abort.signal.aborted && setFailed(true),
    )
    return () => abort.abort()
  }, [ids, attempt])

  // While it is being saved, a change would be lost.
  const change = (name: string, now: Row['now']) => !act.pending && setRows((all) => all && all.map((row) => (row.name === name ? { ...row, now } : row)))
  const add = (name: string) =>
    !act.pending &&
    setRows((all) => {
      if (!all) return all
      const there = all.find((row) => sameName(row.name, name))
      return there ? all.map((row) => (row === there ? { ...row, now: 'all' } : row)) : [{ id: null, name, was: 'none', count: 0, now: 'all' }, ...all]
    })

  const save = async (e: FormEvent) => {
    e.preventDefault()
    if (act.pending || !rows) return
    const last = cleanName(typed)
    const added = rows.filter((row) => row.now === 'all' && row.was !== 'all').map((row) => row.name)
    if (last && !rows.some((row) => row.now === 'all' && sameName(row.name, last))) added.push(last)
    const removed = rows.filter((row) => row.now === 'none' && row.was !== 'none' && !sameName(row.name, last)).map((row) => row.id!)
    if (added.length + removed.length === 0) return onClose()
    let count = 0
    const saved = await act.run(async () => {
      count = (await applyTags(ids, { add: added, remove: removed })).count
    })
    if (!saved) return
    onSaved(t('tags.dialog.saved', { count }))
    onClose()
  }

  return (
    <Dialog open onClose={onClose} labelledBy="tags-title" className="album-dialog tags-dialog">
      <h2 id="tags-title">{t('tags.dialog.title', { count: ids.length })}</h2>
      {failed ? (
        <LoadFailed
          message={t('tags.dialog.failed')}
          onRetry={() => {
            setFailed(false)
            setAttempt((n) => n + 1)
          }}
        />
      ) : !rows ? (
        <Loading shape="page" label={t('tags.dialog.loading')} />
      ) : (
        <form onSubmit={(e) => void save(e)} noValidate>
          <TagInput without={rows.filter((row) => row.now === 'all').map((row) => row.name)} onAdd={add} onText={setTyped} />
          {rows.length === 0 ? (
            <p className="field-hint">{t('tags.dialog.none')}</p>
          ) : (
            <>
              <fieldset className="tag-choices">
                <legend className="sr-only">{t('tags.dialog.list')}</legend>
                {rows.map((row) => (
                  <Choice key={row.name} row={row} photos={photos} onChange={(now) => change(row.name, now)} />
                ))}
              </fieldset>
              <p className="field-hint">{t('tags.dialog.hint')}</p>
            </>
          )}
          {act.error && (
            <p className="field-error" role="alert">
              {act.error}
            </p>
          )}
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

function Choice({ row, photos, onChange }: { row: Row; photos: number; onChange: (now: Row['now']) => void }) {
  const { t } = useTranslation()
  const box = useRef<HTMLInputElement>(null)
  const some = row.now === 'some'
  // There is no attribute for it.
  useEffect(() => {
    if (box.current) box.current.indeterminate = some
  }, [some])
  return (
    <label className="facet-option">
      <input
        ref={box}
        type="checkbox"
        checked={row.now === 'all'}
        // Half ticked, ticked, empty, and (where it was so) half ticked again.
        onChange={() => onChange(some ? 'all' : row.now === 'all' ? 'none' : row.was === 'some' ? 'some' : 'all')}
      />
      <span className="facet-option__label">{row.name}</span>
      {row.now === 'some' && <span className="facet-option__count">{t('tags.dialog.some', { count: row.count, total: photos })}</span>}
    </label>
  )
}
