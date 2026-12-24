import { useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { FacetOption } from '../components/FacetOption'
import { Icon } from '../components/Icon'
import type { PlaceFacetData } from '../filters/facets'
import { toggleValue } from '../filters/model'
import { PlaceCredit } from './PlaceCredit'
import { answersTo, placeName } from './names'
import { pathTo, placeTree, searchTree, togglePlace, type TreeNode } from './tree'
import './PlaceFacet.css'

type Props = {
  selected: string[]
  onChange: (next: string[]) => void
  data: PlaceFacetData | undefined
  /** The counts have arrived (a value they do not list has none). */
  loaded: boolean
  /** Shown until then. */
  waiting: ReactNode
}

/**
 * The Place facet (OP-046): the user's own places, then countries, each opening its regions and cities, with counts
 * and a search over the names. Choosing a country or region takes everything in it. "No location" and "No place name"
 * are listed when there are such photos.
 */
export function PlaceFacet({ selected, onChange, data, loaded, waiting }: Props) {
  const { t } = useTranslation()
  const [text, setText] = useState('')
  const tree = useMemo(() => (data ? placeTree(data) : []), [data])
  // Opens where something is chosen; from then on the user's own.
  const [toggled, setToggled] = useState<Map<string, boolean>>(() => new Map())
  const chosen = useMemo(() => new Set(selected.flatMap((id) => pathTo(tree, id).slice(0, -1).map((n) => n.id))), [tree, selected])
  const found = useMemo(() => searchTree(tree, text), [tree, text])
  const searching = text.trim() !== ''
  const isOpen = (id: string) => toggled.get(id) ?? (chosen.has(id) || (searching && found.open.has(id)))
  const personal = (data?.personal ?? []).filter((p) => answersTo(p, text))
  const known = new Set(['none', 'unnamed', ...(data?.personal ?? []).map((p) => p.id)])
  // A place of the link that the counts do not know (someone else's, or deleted): it can still be taken out.
  const unknown = loaded ? selected.filter((id) => !known.has(id) && pathTo(tree, id).length === 0) : []
  const special = (['none', 'unnamed'] as const).filter((id) => !searching && ((data?.[id] ?? 0) > 0 || selected.includes(id)))
  const nothing = loaded && tree.length === 0 && (data?.personal.length ?? 0) === 0

  const search = (next: string) => {
    setText(next)
    setToggled(new Map())
  }

  const branch = (nodes: readonly TreeNode[], label?: string) => (
    <ul className="place-tree" role="list" aria-label={label}>
      {nodes.map((node) => {
        const name = placeName(node)
        const open = isOpen(node.id)
        return (
          <li key={node.id}>
            <div className="date-facet__year-row">
              <FacetOption
                label={name}
                count={node.count}
                checked={selected.includes(node.id)}
                onToggle={() => onChange(togglePlace(selected, node.id, tree))}
              />
              {node.children.length > 0 && (
                <button
                  type="button"
                  className="date-facet__expand"
                  aria-expanded={open}
                  aria-label={t('places.placesIn', { name })}
                  onClick={() => setToggled((m) => new Map(m).set(node.id, !open))}
                >
                  <Icon name={open ? 'chevron-up' : 'chevron-down'} />
                </button>
              )}
            </div>
            {open && node.children.length > 0 && branch(node.children, t('places.placesIn', { name }))}
          </li>
        )
      })}
    </ul>
  )

  // The search box would move when the places arrive above it: it comes with them.
  if (!loaded && selected.length === 0) return waiting

  return (
    <div className="place-facet">
      {!nothing && (
        <div className="place-facet__search">
          <input
            type="search"
            className="input"
            aria-label={t('places.find')}
            placeholder={t('places.find')}
            value={text}
            onChange={(e) => search(e.target.value)}
          />
        </div>
      )}
      {(nothing || (searching && personal.length === 0 && found.nodes.length === 0)) && (
        <p className="facet-group__empty" role="status">
          {searching ? t('places.noMatch', { text: text.trim() }) : t('filters.noValues')}
        </p>
      )}
      {(special.length > 0 || unknown.length > 0) && (
        <fieldset className="facet-group">
          <legend className="sr-only">{t('filters.facet.place')}</legend>
          {special.map((id) => (
            <FacetOption
              key={id}
              label={t(`places.special.${id}`)}
              count={data?.[id]}
              checked={selected.includes(id)}
              onToggle={() => onChange(toggleValue(selected, id))}
            />
          ))}
          {unknown.map((id) => (
            <FacetOption key={id} label={t('places.unknown')} count={0} checked onToggle={() => onChange(toggleValue(selected, id))} />
          ))}
        </fieldset>
      )}
      {personal.length > 0 && (
        <fieldset className="facet-group">
          <legend className="facet-group__legend">{t('places.yours')}</legend>
          {personal.map((p) => (
            <FacetOption key={p.id} label={p.name} count={p.count} checked={selected.includes(p.id)} onToggle={() => onChange(toggleValue(selected, p.id))} />
          ))}
        </fieldset>
      )}
      {found.nodes.length > 0 && (
        <fieldset className="facet-group">
          <legend className={personal.length > 0 ? 'facet-group__legend' : 'sr-only'}>{t('places.countries')}</legend>
          {branch(found.nodes)}
        </fieldset>
      )}
      {!nothing && <PlaceCredit />}
    </div>
  )
}
