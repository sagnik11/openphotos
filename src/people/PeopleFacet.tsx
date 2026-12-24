import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import type { PersonCount } from '../filters/facets'
import { toggleValue, type PeopleMatch } from '../filters/model'
import { formatNumber } from '../i18n/format'
import { fold } from '../places/names'
import { cx } from '../ui/cx'
import { SegmentedControl } from '../ui/SegmentedControl'
import { FacePicture } from './FacePicture'
import './people.css'

type Props = {
  selected: string[]
  match: PeopleMatch
  onChange: (next: { personIds?: string[]; peopleMatch?: PeopleMatch }) => void
  people: PersonCount[] | undefined
  loaded: boolean
  /** Shown until the people are there, and where there are none. */
  waiting: ReactNode
}

/** More people than this get a box to find one by name. */
const FIND_FROM = 9

/** The People filter: who is in the photo, any of the chosen people or all of them together. */
export default function PeopleFacet({ selected, match, onChange, people = [], loaded, waiting }: Props) {
  const { t } = useTranslation()
  const [text, setText] = useState('')
  const wanted = fold(text.trim())
  const known = new Set(people.map((p) => p.id))
  // Somebody who is hidden or gone since: can still be taken out.
  const all = [...people, ...(loaded ? selected.filter((id) => !known.has(id)).map((id) => ({ id, name: null, count: 0, coverFaceId: null })) : [])]
  const shown = all.filter((p) => !wanted || (p.name && fold(p.name).includes(wanted)))
  if (!loaded || all.length === 0) return waiting
  return (
    <div className="people-facet">
      <SegmentedControl<PeopleMatch>
        aria-label={t('people.facet.match')}
        value={match}
        onChange={(peopleMatch) => onChange({ peopleMatch })}
        options={[
          { value: 'any', label: t('people.facet.any') },
          { value: 'all', label: t('people.facet.all') },
        ]}
      />
      {people.length >= FIND_FROM && (
        <input type="search" className="input" aria-label={t('people.pick.find')} placeholder={t('people.pick.find')} value={text} onChange={(e) => setText(e.target.value)} />
      )}
      <fieldset className="facet-group">
        <legend className="sr-only">{t('people.title')}</legend>
        {shown.map((p) => {
          const checked = selected.includes(p.id)
          const disabled = p.count === 0 && !checked
          return (
            <label key={p.id} className={cx('facet-option', disabled && 'is-disabled')}>
              <input type="checkbox" checked={checked} disabled={disabled} onChange={() => onChange({ personIds: toggleValue(selected, p.id) })} />
              <FacePicture faceId={p.coverFaceId} className="face-picture--small" />
              <span className="facet-option__label">{p.name ?? t('people.unnamed')}</span>
              <span className="facet-option__count">{formatNumber(p.count)}</span>
            </label>
          )
        })}
        {shown.length === 0 && (
          <p className="facet-group__empty" role="status">
            {t('people.pick.none')}
          </p>
        )}
      </fieldset>
    </div>
  )
}
