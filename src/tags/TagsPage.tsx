/** Tags (`/tags`): all of the user's tags with how many photos have them; rename, merge and delete. And suggested ones. */
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import '../i18n/tags'
import { isApiError } from '../api/http'
import { useAction } from '../auth/useAction'
import { Icon } from '../components/Icon'
import type { ToastInput } from '../hooks/useToast'
import { searchWorks, useMl } from '../ml/state'
import { fold } from '../places/names'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'
import { Loading, LoadFailed } from '../ui/Loading'
import { onReturnFocus, returnFocus } from '../ui/returnFocus'
import { cleanName, deleteTag, MAX_NAME, renameTag } from './api'
import { reloadTags, useTags, type Tag } from './state'
import { SuggestedTags } from './SuggestedTags'
import './tags.css'

/** More tags than this get a box to find one by name. */
const FIND_FROM = 9

type Props = { setToast: (toast: ToastInput) => void }

export function TagsPage({ setToast }: Props) {
  const { t } = useTranslation()
  const { tags, status } = useTags()
  const suggests = searchWorks(useMl())
  const [text, setText] = useState('')
  const [dialog, setDialog] = useState<{ kind: 'rename' | 'delete'; tag: Tag } | null>(null)
  const wanted = fold(text.trim())
  const shown = (tags ?? []).filter((tag) => fold(tag.name).includes(wanted))
  const list = useRef<HTMLUListElement>(null)

  // The button that opened a dialog goes with its tag, once the list is there anew: focus is then on the tag that took
  // its place.
  const at = useRef(-1)
  useEffect(
    () =>
      onReturnFocus(() => {
        const rows = at.current < 0 ? undefined : list.current?.children
        const target = rows?.[Math.min(at.current, rows.length - 1)]?.querySelector('a')
        target?.focus({ preventScroll: true })
        return !!target
      }),
    [],
  )
  useEffect(() => {
    if (at.current >= 0) returnFocus()
  }, [tags])
  const open = (kind: 'rename' | 'delete', tag: Tag) => {
    at.current = shown.indexOf(tag)
    setDialog({ kind, tag })
  }

  return (
    <section className="content">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1>{t('tags.title')}</h1>
        </div>
      </div>
      {!tags ? (
        status === 'failed' ? (
          <LoadFailed message={t('tags.page.failed')} onRetry={() => void reloadTags()} />
        ) : (
          <Loading shape="page" label={t('tags.page.loading')} />
        )
      ) : tags.length === 0 ? (
        <div className="empty" role="status">
          <Icon name="tag" />
          <h2>{t('tags.page.emptyTitle')}</h2>
          <p>{t('tags.page.emptyBody')}</p>
        </div>
      ) : (
        <div className="tags-page">
          <p className="field-hint">{t('tags.page.private')}</p>
          {(tags.length >= FIND_FROM || text !== '') && (
            <input type="search" className="input" aria-label={t('tags.facet.find')} placeholder={t('tags.facet.find')} value={text} onChange={(e) => setText(e.target.value)} />
          )}
          <ul ref={list} role="list" className="tag-rows">
            {shown.map((tag) => (
              <li key={tag.id}>
                <Link to={{ pathname: '/', search: `?tag=${encodeURIComponent(tag.id)}` }}>
                  <span className="tag-rows__name">{tag.name}</span> <span className="tag-rows__count">{t('library.photoCount', { count: tag.count })}</span>
                </Link>
                <Button variant="ghost" aria-label={t('tags.page.renameOf', { name: tag.name })} onClick={() => open('rename', tag)}>
                  {t('tags.page.rename')}
                </Button>
                <Button variant="ghost" aria-label={t('tags.page.deleteOf', { name: tag.name })} onClick={() => open('delete', tag)}>
                  {t('tags.page.delete')}
                </Button>
              </li>
            ))}
          </ul>
          {shown.length === 0 && (
            <p className="field-hint" role="status">
              {t('tags.facet.noMatch')}
            </p>
          )}
        </div>
      )}
      {tags && suggests && <SuggestedTags />}
      {dialog?.kind === 'rename' && <RenameDialog tag={dialog.tag} all={tags ?? []} setToast={setToast} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'delete' && <DeleteDialog tag={dialog.tag} setToast={setToast} onClose={() => setDialog(null)} />}
    </section>
  )
}

type DialogProps = Props & { tag: Tag; onClose: () => void }

/** Renames a tag. If another one has the name, it asks whether to make them one. */
function RenameDialog({ tag, all, setToast, onClose }: DialogProps & { all: Tag[] }) {
  const { t } = useTranslation()
  const act = useAction()
  const [name, setName] = useState(tag.name)
  const [error, setError] = useState<string | undefined>()
  /** The name of the tag that is there already, as it is spelled. */
  const [same, setSame] = useState<string | null>(null)

  const save = async (e: FormEvent) => {
    e.preventDefault()
    if (act.pending) return
    const wanted = cleanName(name)
    if (!wanted) return setError(t('tags.rename.required'))
    if (wanted === tag.name) return onClose()
    let taken: string | null = null
    let left = wanted
    const saved = await act.run(async () => {
      try {
        left = (await renameTag(tag.id, wanted)).name
      } catch (caught) {
        if (!isApiError(caught) || caught.code !== 'name_taken') throw caught
        const id = caught.detail.tagId
        taken = all.find((other) => other.id === id)?.name ?? wanted
      }
    })
    if (!saved) return
    if (taken !== null) return setSame(taken)
    setToast(t('tags.rename.done', { name: left }))
    onClose()
  }
  const merge = async () => {
    let left = same!
    if (!(await act.run(async () => void (left = (await renameTag(tag.id, cleanName(name), true)).name)))) return
    setToast(t('tags.rename.merged', { name: left }))
    onClose()
  }

  const failure = act.error && (
    <p className="field-error" role="alert">
      {act.error}
    </p>
  )
  return (
    <Dialog open onClose={onClose} labelledBy="tag-rename-title" className="album-dialog">
      {same !== null ? (
        <>
          <h2 id="tag-rename-title">{t('tags.rename.sameTitle', { name: same })}</h2>
          <p>{t('tags.rename.sameBody', { name: same, from: tag.name })}</p>
          {failure}
          <div className="dialog-actions">
            <Button variant="ghost" disabled={act.pending} onClick={() => setSame(null)}>
              {t('tags.rename.other')}
            </Button>
            <Button variant="primary" busy={act.pending} busyText={t('busy.saving')} onClick={() => void merge()} autoFocus>
              {t('tags.rename.merge')}
            </Button>
          </div>
        </>
      ) : (
        <form onSubmit={(e) => void save(e)} noValidate>
          <h2 id="tag-rename-title">{t('tags.rename.title', { name: tag.name })}</h2>
          <TextField
            label={t('tags.rename.label')}
            value={name}
            maxLength={MAX_NAME}
            error={error}
            autoComplete="off"
            autoFocus
            readOnly={act.pending}
            onChange={(e) => {
              setName(e.target.value)
              setError(undefined)
            }}
          />
          {failure}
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

function DeleteDialog({ tag, setToast, onClose }: DialogProps) {
  const { t } = useTranslation()
  const act = useAction()
  const remove = async () => {
    const gone = await act.run(async () => {
      try {
        await deleteTag(tag.id)
      } catch (caught) {
        // Deleted elsewhere: as wanted.
        if (!isApiError(caught) || caught.status !== 404) throw caught
      }
    })
    if (!gone) return
    setToast(t('tags.delete.done', { name: tag.name }))
    onClose()
  }
  return (
    <Dialog open onClose={onClose} labelledBy="tag-delete-title" className="album-dialog">
      <h2 id="tag-delete-title">{t('tags.delete.title', { name: tag.name })}</h2>
      <p>{t('tags.delete.body', { count: tag.count })}</p>
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button variant="danger" busy={act.pending} busyText={t('busy.deleting')} onClick={() => void remove()}>
          {t('tags.page.delete')}
        </Button>
      </div>
    </Dialog>
  )
}
