import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/tags'
import { FacetOption } from '../components/FacetOption'
import type { TagCount } from '../filters/facets'
import { toggleValue, type TagsMatch } from '../filters/model'
import { fold } from '../places/names'
import { SegmentedControl } from '../ui/SegmentedControl'
import './tags.css'

type Props = {
  selected: string[]
  match: TagsMatch
  onChange: (next: { tagIds?: string[]; tagsMatch?: TagsMatch }) => void
  tags: TagCount[] | undefined
  loaded: boolean
  /** Shown until the tags are there, and where there are none. */
  waiting: ReactNode
}

/** More tags than this get a box to find one by name. */
const FIND_FROM = 9

/** The Tags filter: photos with any of the chosen tags, or with all of them. */
export default function TagFacet({ selected, match, onChange, tags = [], loaded, waiting }: Props) {
  const { t } = useTranslation()
  const [text, setText] = useState('')
  const wanted = fold(text.trim())
  const known = new Set(tags.map((tag) => tag.id))
  // One that was deleted since: can still be taken out.
  const all = [...tags, ...(loaded ? selected.filter((id) => !known.has(id)).map((id) => ({ id, name: t('filters.unknownTag'), count: 0 })) : [])]
  const shown = all.filter((tag) => fold(tag.name).includes(wanted))
  if (!loaded || all.length === 0) return waiting
  return (
    <div className="tag-facet">
      <SegmentedControl<TagsMatch>
        aria-label={t('tags.facet.match')}
        value={match}
        onChange={(tagsMatch) => onChange({ tagsMatch })}
        options={[
          { value: 'any', label: t('tags.facet.any') },
          { value: 'all', label: t('tags.facet.all') },
        ]}
      />
      {(all.length >= FIND_FROM || text !== '') && (
        <input type="search" className="input" aria-label={t('tags.facet.find')} placeholder={t('tags.facet.find')} value={text} onChange={(e) => setText(e.target.value)} />
      )}
      <fieldset className="facet-group">
        <legend className="sr-only">{t('tags.title')}</legend>
        {shown.map((tag) => (
          <FacetOption key={tag.id} label={tag.name} count={tag.count} checked={selected.includes(tag.id)} onToggle={() => onChange({ tagIds: toggleValue(selected, tag.id) })} />
        ))}
        {shown.length === 0 && (
          <p className="facet-group__empty" role="status">
            {t('tags.facet.noMatch')}
          </p>
        )}
      </fieldset>
    </div>
  )
}
