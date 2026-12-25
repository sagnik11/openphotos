import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import '../i18n/tags'
import { isApiError } from '../api/http'
import { useAction } from '../auth/useAction'
import { Icon } from '../components/Icon'
import { searchWorks, useMl } from '../ml/state'
import { Button } from '../ui/Button'
import { applyTags, photoTags, sameName } from './api'
import { PhotoSuggestions } from './PhotoSuggestions'
import { onTagsChanged, type TagRef } from './state'
import { TagInput } from './TagInput'
import './tags.css'

type Loaded = { id: string; tags: TagRef[] | null; failed: boolean }

const byName = (a: TagRef, b: TagRef) => a.name.localeCompare(b.name)

/** The tags of one of the user's own photos, in the viewer's info panel. Each links to the photos that have it. */
export default function PhotoTags({ assetId }: { assetId: string }) {
  const { t } = useTranslation()
  const act = useAction()
  const suggests = searchWorks(useMl())
  const [state, setState] = useState<Loaded>({ id: assetId, tags: null, failed: false })
  const [absent, setAbsent] = useState(false)
  const [said, setSaid] = useState('')
  const section = useRef<HTMLElement>(null)
  const asked = useRef<AbortController | null>(null)

  const load = useCallback(() => {
    asked.current?.abort()
    const abort = new AbortController()
    asked.current = abort
    photoTags(assetId, abort.signal).then(
      (tags) => !abort.signal.aborted && setState({ id: assetId, tags, failed: false }),
      (error: unknown) => {
        if (abort.signal.aborted) return
        // A server from before tags, or a photo that is gone since: nothing to show.
        if (isApiError(error) && error.status === 404) setAbsent(true)
        // What is there stays.
        else setState((s) => (s.id === assetId && s.tags ? s : { id: assetId, tags: null, failed: true }))
      },
    )
  }, [assetId])
  useEffect(() => {
    load()
    const leave = onTagsChanged(load)
    return () => {
      leave()
      asked.current?.abort()
    }
  }, [load])

  const toField = useCallback(() => section.current?.querySelector('input')?.focus(), [])

  if (absent) return null
  const current = state.id === assetId ? state : { id: assetId, tags: null, failed: false }
  const { tags, failed } = current

  const change = (over: (tags: TagRef[]) => TagRef[]) => setState((s) => (s.id === assetId && s.tags ? { ...s, tags: over(s.tags).sort(byName) } : s))
  const add = (name: string) =>
    act.run(async () => {
      const { added } = await applyTags([assetId], { add: [name] })
      change((all) => [...all.filter((tag) => !added.some((a) => a.id === tag.id)), ...added])
      setSaid(t('tags.photo.added', { name: added[0]?.name ?? name }))
    })
  const remove = (tag: TagRef) =>
    act.run(async () => {
      await applyTags([assetId], { remove: [tag.id] })
      change((all) => all.filter((other) => other.id !== tag.id))
      setSaid(t('tags.photo.removed', { name: tag.name }))
      // Its button is gone: on to the field.
      toField()
    })

  return (
    <section ref={section} className="photo-tags" aria-labelledby="photo-tags-title">
      <h4 id="photo-tags-title">{t('tags.title')}</h4>
      {failed ? (
        <p className="info-note">
          {t('tags.photo.failed')}{' '}
          <Button variant="ghost" onClick={load}>
            {t('error.retry')}
          </Button>
        </p>
      ) : !tags ? (
        <p className="info-note" role="status">
          {t('status.loading')}
        </p>
      ) : (
        <>
          {tags.length === 0 ? (
            <p className="info-note">{t('tags.photo.none')}</p>
          ) : (
            <ul role="list" className="tag-list">
              {tags.map((tag) => (
                <li key={tag.id} className="chip">
                  <Link to={{ pathname: '/', search: `?tag=${encodeURIComponent(tag.id)}` }}>{tag.name}</Link>
                  <button type="button" className="chip__remove" aria-label={t('chip.remove', { label: tag.name })} aria-disabled={act.pending || undefined} onClick={() => !act.pending && void remove(tag)}>
                    <Icon name="close" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          <TagInput key={assetId} without={tags.map((tag) => tag.name)} onAdd={(name) => !tags.some((tag) => sameName(tag.name, name)) && void add(name)} />
          {suggests && <PhotoSuggestions assetId={assetId} onDone={toField} />}
        </>
      )}
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <p className="sr-only" role="status">
        {said}
      </p>
    </section>
  )
}
