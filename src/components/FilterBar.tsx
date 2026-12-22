import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import type { FacetsAnswer, FacetsState, ValueCount } from '../filters/facets'
import {
  activeFilterCount,
  chipsOf,
  clearAll,
  facetCount,
  FACETS,
  fileTypeLabel,
  KINDS,
  ORIENTATIONS,
  SORTS,
  todayDayOfYear,
  toggleValue,
  type ChipSpec,
  type FacetId,
  type FilterState,
  type Kind,
  type Orientation,
  type SortKey,
} from '../filters/model'
import { formatDate, formatNumber } from '../i18n/format'
import { monthLabel } from '../timeline/labels'
import { Button, IconButton } from '../ui/Button'
import { Chip } from '../ui/Chip'
import { cx } from '../ui/cx'
import { Dialog } from '../ui/Dialog'
import { Menu } from '../ui/Menu'
import { Popover } from '../ui/Popover'
import { useDelayed } from '../ui/useDelayed'
import { VisuallyHidden } from '../ui/VisuallyHidden'
import { PlaceFacet } from '../places/PlaceFacet'
import { namesById } from '../places/tree'
import { FacetOption as Option } from './FacetOption'
import { Icon } from './Icon'

type Props = {
  state: FilterState
  /** A new state (written to the URL as a new history entry). */
  onChange: (next: FilterState) => void
  facets: FacetsState
  /** How many items the filter matches, when known (the live result count). */
  count: number | null
  /** Another list is on its way; the count says so in the meantime. */
  pending?: boolean
  /** Offer "Added by" (an album shared with the user, where several people add photos). */
  uploaders: boolean
  /** On the map (OP-045): no Location facet (every photo there has one) and no sort. */
  map?: boolean
  /** Facets the page itself decides (the place, on a place's page). */
  hide?: readonly FacetId[]
  /** Offer the Album facet (not on an album's own page, where it would widen the page's scope). */
  albumFacet?: boolean
  /** Offer "Album order" in the sort menu (an album's page). */
  albumSort?: boolean
  /** The view switcher, next to the sort menu. */
  views?: ReactNode
}

type Data = FacetsAnswer['facets'] | null

/**
 * The filter bar (OP-037, 04-browse-sort-filter.md section 5): a `toolbar` of facet buttons, each opening a popover of
 * values with live counts (from `POST /api/facets`, computed against every other facet), the sort menu, a chip for
 * each active filter with "Clear all", and the result count as a polite live region. Changes apply at once. On small
 * screens the facet buttons collapse into one "Filters (n)" button that opens a bottom sheet with the same groups.
 */
export function FilterBar({ state: urlState, onChange: commit, facets, count, pending = false, uploaders, views, map = false, hide, albumFacet = true, albumSort = false }: Props) {
  const { t } = useTranslation()
  // A change shows at once (a checkbox is checked the moment it is clicked); the URL, which the navigation updates a
  // moment later, then takes over again.
  const [optimistic, setOptimistic] = useState<{ base: FilterState; value: FilterState } | null>(null)
  const state = optimistic && optimistic.base === urlState ? optimistic.value : urlState
  const onChange = (next: FilterState) => {
    setOptimistic({ base: urlState, value: next })
    commit(next)
  }
  const updating = useDelayed(pending)
  const [open, setOpen] = useState<FacetId | null>(null)
  const [active, setActive] = useState(0)
  const [sheet, setSheet] = useState(false)
  const data = facets.data?.facets ?? null
  const shown = FACETS.filter((f) => (f !== 'uploadedBy' || uploaders) && (f !== 'location' || !map) && (f !== 'album' || albumFacet) && !hide?.includes(f))
  const filtered = activeFilterCount(state)
  const chips = chipsOf(state)

  function onToolbarKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const target = e.target as HTMLElement
    if (!target.matches('[data-facet-trigger]') || e.altKey || e.ctrlKey || e.metaKey) return
    const triggers = [...e.currentTarget.querySelectorAll<HTMLElement>('[data-facet-trigger]')]
    const at = triggers.indexOf(target)
    const n = triggers.length
    let to = -1
    if (e.key === 'ArrowRight') to = (at + 1) % n
    else if (e.key === 'ArrowLeft') to = (at - 1 + n) % n
    else if (e.key === 'Home') to = 0
    else if (e.key === 'End') to = n - 1
    else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setOpen(shown[at] ?? null)
      return
    }
    if (to < 0) return
    e.preventDefault()
    setActive(to)
    triggers[to].focus()
  }

  const sorts: readonly SortKey[] = albumSort ? ['album', ...SORTS] : SORTS
  const sortItems = sorts.map((key) => ({
    id: key,
    label: t(`filters.sort.${key}`),
    checked: state.sort === key,
    onSelect: () => onChange({ ...state, sort: key }),
  }))

  return (
    <div className={cx('filter-bar', facets.busy && 'is-busy')}>
      <div className="filter-bar__row">
        <div className={cx('filter-bar__controls', shown.length > 9 && 'has-many')}>
          <div role="toolbar" aria-label={t('filters.toolbar')} className="filter-bar__facets" onKeyDown={onToolbarKeyDown}>
            {shown.map((facet, i) => (
              <FacetButton
                key={facet}
                facet={facet}
                selected={facetCount(state, facet)}
                open={open === facet}
                onOpenChange={(next) => setOpen(next ? facet : open === facet ? null : open)}
                tabIndex={i === Math.min(active, shown.length - 1) ? 0 : -1}
                onFocus={() => setActive(i)}
              >
                <FacetContent facet={facet} state={state} onChange={onChange} data={data} />
              </FacetButton>
            ))}
          </div>
          <Button className="filter-bar__sheet-btn" aria-haspopup="dialog" onClick={() => setSheet(true)}>
            {t('filters.open', { count: filtered })}
          </Button>
          <div className="filter-bar__end">
            {views}
            {!map && (
            <Menu
              className="filter-bar__sort"
              label={t('filters.sortLabel', { sort: t(`filters.sort.${state.sort}`) })}
              text={
                <span>
                  {t('filters.sortTitle')}
                  <span className="filter-bar__sort-value">{t('filters.sortValue', { sort: t(`filters.sort.${state.sort}`) })}</span>
                </span>
              }
              align="end"
              items={sortItems}
            />
            )}
          </div>
        </div>
      </div>
      {chips.length > 0 && (
        <div className="filter-chips" role="group" aria-label={t('filters.active')}>
          {chips.map((chip) => (
            <Chip key={chip.key} label={chipLabel(chip, t, data)} onRemove={() => onChange(chip.remove(state))} />
          ))}
          <Button variant="ghost" className="filter-chips__clear" onClick={() => onChange(clearAll(state))}>
            {t('filters.clearAll')}
          </Button>
        </div>
      )}
      {/* Always in the page, so screen readers announce a change of its text. */}
      <p className={cx('filter-bar__count', filtered === 0 && 'is-idle')} role="status">
        {filtered > 0 && count !== null ? t('filters.results', { count }) : filtered > 0 && updating ? t('filters.updating') : ''}
      </p>
      <FilterSheet
        open={sheet}
        onClose={() => setSheet(false)}
        state={state}
        onChange={onChange}
        data={data}
        facets={shown}
        count={count}
        sorts={map ? [] : sorts}
      />
    </div>
  )
}

type ButtonProps = {
  facet: FacetId
  selected: number
  open: boolean
  onOpenChange: (open: boolean) => void
  tabIndex: number
  onFocus: () => void
  children: ReactNode
}

/** A facet's button and its popover (a `dialog` named by the facet). Opening it moves focus to its first value. */
function FacetButton({ facet, selected, open, onOpenChange, tabIndex, onFocus, children }: ButtonProps) {
  const { t } = useTranslation()
  const panelRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const name = t(`filters.facet.${facet}`)
  const latest = useRef(onOpenChange)
  useEffect(() => {
    latest.current = onOpenChange
  })
  useEffect(() => {
    if (!open) return
    panelRef.current?.querySelector<HTMLElement>('input:not(:disabled), button:not(:disabled)')?.focus()
    // Esc closes the popover wherever focus is: Safari does not focus a checkbox that is clicked, so focus may be
    // outside the popover (on the page) while it is open. Caught before the page's own Esc (clearing the selection).
    const onKeyDown = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return
      e.preventDefault()
      latest.current(false)
      triggerRef.current?.focus()
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [open])
  return (
    <Popover
      open={open}
      onOpenChange={onOpenChange}
      label={name}
      panelRef={panelRef}
      className="facet"
      panelClassName={cx('facet-panel', facet === 'date' && 'facet-panel--date')}
      trigger={({ ref, ...props }) => (
        <button
          {...props}
          ref={(el) => {
            ref.current = el
            triggerRef.current = el
          }}
          type="button"
          className={cx('btn btn--secondary facet-trigger', selected > 0 && 'is-active')}
          tabIndex={tabIndex}
          onFocus={onFocus}
          data-facet-trigger=""
        >
          <span>
            {name}
            {selected > 0 && <VisuallyHidden> {t('filters.selectedCount', { count: selected })}</VisuallyHidden>}
          </span>
          {selected > 0 && (
            <span className="facet-trigger__badge" aria-hidden="true">
              {formatNumber(selected)}
            </span>
          )}
          <Icon name="chevron-down" />
        </button>
      )}
    >
      {children}
    </Popover>
  )
}

type ContentProps = { facet: FacetId; state: FilterState; onChange: (next: FilterState) => void; data: Data }

/** The values of one facet: the same in a popover and in the mobile sheet. */
function FacetContent({ facet, state, onChange, data }: ContentProps) {
  const { t } = useTranslation()
  const name = useId()
  switch (facet) {
    case 'date':
      return <DateFacet state={state} onChange={onChange} data={data} />
    case 'kind':
      return (
        <OptionList quiet legend={t('filters.facet.kind')}>
          {KINDS.map((kind) => (
            <Option
              key={kind}
              label={t(`filters.kind.${kind}`)}
              count={countOf(data?.kind, kind, !!data)}
              checked={state.kinds.includes(kind)}
              onToggle={() => onChange({ ...state, kinds: toggleValue(state.kinds, kind) })}
            />
          ))}
        </OptionList>
      )
    case 'camera':
      return (
        <>
          <ValueList
            legend={t('filters.camera.make')}
            values={withSelected(data?.cameraMake, state.makes, !!data)}
            label={(v) => v}
            selected={state.makes}
            onToggle={(v) => onChange({ ...state, makes: toggleValue(state.makes, v) })}
          />
          <ValueList
            legend={t('filters.camera.model')}
            values={withSelected(data?.cameraModel, state.models, !!data)}
            label={(v) => v}
            selected={state.models}
            onToggle={(v) => onChange({ ...state, models: toggleValue(state.models, v) })}
          />
        </>
      )
    case 'lens':
      return (
        <ValueList
          quiet
          legend={t('filters.facet.lens')}
          values={withSelected(data?.lens, state.lenses, !!data)}
          label={(v) => (v === '' ? t('filters.lens.none') : v)}
          selected={state.lenses}
          onToggle={(v) => onChange({ ...state, lenses: toggleValue(state.lenses, v) })}
        />
      )
    case 'place':
      return <PlaceFacet selected={state.places} onChange={(places) => onChange({ ...state, places })} data={data?.place} loaded={!!data} />
    case 'location':
      return (
        <OptionList quiet legend={t('filters.facet.location')}>
          <Option type="radio" name={name} label={t('filters.location.any')} checked={state.location === null} onToggle={() => onChange({ ...state, location: null })} />
          <Option
            type="radio"
            name={name}
            label={t('filters.location.with')}
            count={data?.location.withLocation}
            checked={state.location === 'with'}
            onToggle={() => onChange({ ...state, location: 'with' })}
          />
          <Option
            type="radio"
            name={name}
            label={t('filters.location.without')}
            count={data?.location.withoutLocation}
            checked={state.location === 'without'}
            onToggle={() => onChange({ ...state, location: 'without' })}
          />
        </OptionList>
      )
    case 'orientation':
      return (
        <OptionList quiet legend={t('filters.facet.orientation')}>
          {ORIENTATIONS.map((o) => (
            <Option
              key={o}
              label={t(`filters.orientation.${o}`)}
              count={countOf(data?.orientation, o, !!data)}
              checked={state.orientations.includes(o)}
              onToggle={() => onChange({ ...state, orientations: toggleValue(state.orientations, o) })}
            />
          ))}
        </OptionList>
      )
    case 'fileType':
      return (
        <ValueList
          quiet
          legend={t('filters.facet.fileType')}
          values={withSelected(data?.fileType, state.fileTypes, !!data)}
          label={fileTypeLabel}
          selected={state.fileTypes}
          onToggle={(v) => onChange({ ...state, fileTypes: toggleValue(state.fileTypes, v) })}
        />
      )
    case 'album': {
      const albums = data?.album ?? []
      const names = new Map(albums.map((a) => [a.id, a.own ? a.name : t('filters.album.shared', { name: a.name })]))
      return (
        <ValueList
          quiet
          legend={t('filters.facet.album')}
          values={withSelected(albums.map((a) => ({ value: a.id, count: a.count })), state.albums, !!data)}
          label={(v) => names.get(v) ?? t('filters.album.unknown')}
          selected={state.albums}
          onToggle={(v) => onChange({ ...state, albums: toggleValue(state.albums, v) })}
        />
      )
    }
    case 'uploadedBy': {
      const people = (data?.uploadedBy ?? []).map((p) => ({ value: p.id, count: p.count }))
      const names = new Map((data?.uploadedBy ?? []).map((p) => [p.id, p.name]))
      return (
        <ValueList
          quiet
          legend={t('filters.facet.uploadedBy')}
          values={withSelected(people, state.uploadedBy, !!data)}
          label={(v) => names.get(v) ?? t('filters.unknownPerson')}
          selected={state.uploadedBy}
          onToggle={(v) => onChange({ ...state, uploadedBy: toggleValue(state.uploadedBy, v) })}
        />
      )
    }
  }
}

const countOf = (list: ValueCount[] | undefined, value: string, loaded: boolean) =>
  list?.find((v) => v.value === value)?.count ?? (loaded ? 0 : undefined)

/** The listed values, plus any selected one the counts do not list (shown with 0 so it can be cleared). */
function withSelected(list: ValueCount[] | undefined, selected: readonly string[], loaded: boolean): Array<{ value: string; count?: number }> {
  const out: Array<{ value: string; count?: number }> = (list ?? []).map((v) => ({ value: v.value, count: v.count }))
  for (const value of selected) if (!out.some((o) => o.value === value)) out.push({ value, count: loaded ? 0 : undefined })
  return out
}

/** A group of values. `quiet`: its legend repeats the facet's name (the popover's or the section's), so it is only
 * for assistive technology. */
function OptionList({ legend, quiet = false, children }: { legend: string; quiet?: boolean; children: ReactNode }) {
  return (
    <fieldset className="facet-group">
      <legend className={cx('facet-group__legend', quiet && 'sr-only')}>{legend}</legend>
      {children}
    </fieldset>
  )
}

type ValueListProps = {
  legend: string
  values: Array<{ value: string; count?: number }>
  label: (value: string) => string
  selected: readonly string[]
  onToggle: (value: string) => void
  quiet?: boolean
}

function ValueList({ legend, values, label, selected, onToggle, quiet }: ValueListProps) {
  const { t } = useTranslation()
  return (
    <OptionList legend={legend} quiet={quiet}>
      {values.length === 0 && <p className="facet-group__empty">{t('filters.noValues')}</p>}
      {values.map((v) => (
        <Option key={v.value} label={label(v.value)} count={v.count} checked={selected.includes(v.value)} onToggle={() => onToggle(v.value)} />
      ))}
    </OptionList>
  )
}

const MONTHS = Array.from({ length: 12 }, (_, i) => i + 1)

const monthName = (month: number, style: 'short' | 'long' = 'short') =>
  formatDate(Date.UTC(2000, month - 1, 1), { month: style, timeZone: 'UTC' })

/** "22 December" for an `MM-DD`. */
const dayOfYearLabel = (value: string) => {
  const [m, d] = value.split('-').map(Number)
  return formatDate(Date.UTC(2000, m - 1, d), { day: 'numeric', month: 'long', timeZone: 'UTC' })
}

/**
 * The Date facet: years with counts, each opening its twelve months (with counts; years and months OR together), a
 * custom range (inclusive dates) and On this day.
 */
function DateFacet({ state, onChange, data }: { state: FilterState; onChange: (next: FilterState) => void; data: Data }) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState<number | null>(() => (state.months.length ? Number([...state.months].sort().at(-1)!.slice(0, 4)) : null))
  const listed = data?.date.years ?? []
  const years = new Map(listed.map((y) => [y.year, y]))
  // Chosen years (and the years of chosen months) that have no items under the other filters still show.
  for (const y of [...state.years, ...state.months.map((m) => Number(m.slice(0, 4)))]) {
    if (!years.has(y)) years.set(y, { year: y, count: data ? 0 : -1, months: [] })
  }
  const rows = [...years.values()].sort((a, b) => b.year - a.year)
  const otd = state.onThisDay ?? todayDayOfYear()
  return (
    <div className="date-facet">
      <fieldset className="facet-group">
        <legend className="facet-group__legend">{t('filters.date.years')}</legend>
        {rows.length === 0 && <p className="facet-group__empty">{t('filters.noValues')}</p>}
        {rows.map((y) => {
          const open = expanded === y.year
          const monthCounts = new Map(y.months.map((m) => [m.month, m.count]))
          return (
            <div key={y.year} className="date-facet__year">
              <div className="date-facet__year-row">
                <Option
                  label={String(y.year)}
                  count={y.count < 0 ? undefined : y.count}
                  checked={state.years.includes(y.year)}
                  onToggle={() => onChange({ ...state, years: toggleValue(state.years, y.year) })}
                />
                <button
                  type="button"
                  className="date-facet__expand"
                  aria-expanded={open}
                  aria-label={t('filters.date.monthsOf', { year: y.year })}
                  onClick={() => setExpanded(open ? null : y.year)}
                >
                  <Icon name={open ? 'chevron-up' : 'chevron-down'} />
                </button>
              </div>
              {open && (
                <div className="date-facet__months" role="group" aria-label={t('filters.date.monthsOf', { year: y.year })}>
                  {MONTHS.map((month) => {
                    const key = `${String(y.year).padStart(4, '0')}-${String(month).padStart(2, '0')}`
                    return (
                      <Option
                        key={key}
                        label={monthName(month)}
                        count={data ? (monthCounts.get(key) ?? 0) : undefined}
                        checked={state.months.includes(key)}
                        onToggle={() => onChange({ ...state, months: toggleValue(state.months, key) })}
                      />
                    )
                  })}
                </div>
              )}
            </div>
          )
        })}
      </fieldset>
      <fieldset className="facet-group date-facet__range">
        <legend className="facet-group__legend">{t('filters.date.range')}</legend>
        <label className="date-facet__field">
          <span>{t('filters.date.from')}</span>
          <input
            type="date"
            className="input"
            value={state.from ?? ''}
            max={state.to ?? undefined}
            onChange={(e) => {
              const from = e.target.value || null
              onChange({ ...state, from, to: from && state.to && state.to < from ? null : state.to })
            }}
          />
        </label>
        <label className="date-facet__field">
          <span>{t('filters.date.to')}</span>
          <input
            type="date"
            className="input"
            value={state.to ?? ''}
            min={state.from ?? undefined}
            onChange={(e) => {
              const to = e.target.value || null
              onChange({ ...state, to, from: to && state.from && state.from > to ? null : state.from })
            }}
          />
        </label>
      </fieldset>
      <div className="facet-group">
        <Option
          label={t('filters.date.onThisDay', { date: dayOfYearLabel(otd) })}
          checked={state.onThisDay !== null}
          onToggle={() => onChange({ ...state, onThisDay: state.onThisDay ? null : otd })}
        />
      </div>
    </div>
  )
}

type SheetProps = {
  open: boolean
  onClose: () => void
  state: FilterState
  onChange: (next: FilterState) => void
  data: Data
  facets: readonly FacetId[]
  count: number | null
  /** The sorts offered (none on the map). */
  sorts: readonly SortKey[]
}

/** Small screens: every facet and the sort in one bottom sheet (a modal dialog), with 44 px targets. */
function FilterSheet({ open, onClose, state, onChange, data, facets, count, sorts }: SheetProps) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <Dialog open={open} onClose={onClose} labelledBy={`${id}title`} className="filter-sheet" surface="none">
      <div className="filter-sheet__head">
        <h2 id={`${id}title`}>{t('filters.title')}</h2>
        <IconButton aria-label={t('filters.close')} onClick={onClose}>
          <Icon name="close" />
        </IconButton>
      </div>
      <div className="filter-sheet__body">
        {sorts.length > 0 && (
          <section className="filter-sheet__section" aria-labelledby={`${id}sort`}>
            <h3 id={`${id}sort`}>{t('filters.sortTitle')}</h3>
            <OptionList quiet legend={t('filters.sortTitle')}>
              {sorts.map((key) => (
                <Option
                  key={key}
                  type="radio"
                  name={`${id}sort-choice`}
                  label={t(`filters.sort.${key}`)}
                  checked={state.sort === key}
                  onToggle={() => onChange({ ...state, sort: key })}
                />
              ))}
            </OptionList>
          </section>
        )}
        {facets.map((facet) => (
          <section key={facet} className="filter-sheet__section" aria-labelledby={`${id}${facet}`}>
            <h3 id={`${id}${facet}`}>{t(`filters.facet.${facet}`)}</h3>
            <FacetContent facet={facet} state={state} onChange={onChange} data={data} />
          </section>
        ))}
      </div>
      <div className="filter-sheet__foot">
        <Button variant="ghost" onClick={() => onChange(clearAll(state))} disabled={activeFilterCount(state) === 0}>
          {t('filters.clearAll')}
        </Button>
        <Button variant="primary" onClick={onClose}>
          {count === null ? t('filters.done') : t('filters.show', { count })}
        </Button>
      </div>
    </Dialog>
  )
}

type T = TFunction

const formatDay = (date: string) => {
  const [y, m, d] = date.split('-').map(Number)
  const at = new Date(0)
  at.setUTCFullYear(y, m - 1, d)
  return formatDate(at, { dateStyle: 'medium', timeZone: 'UTC' })
}

/** A chip's text: "Type: Video", "Month: June 2024", "Camera: 5 selected". */
function chipLabel(chip: ChipSpec, t: T, data: Data): string {
  if (chip.kind === 'search') return t('filters.chip.search', { value: chip.value })
  if (chip.kind === 'many') return t('filters.chip.many', { facet: t(`filters.facet.${chip.facet}`), count: chip.count })
  const v = chip.value
  switch (chip.field) {
    case 'year':
      return t('filters.chip.year', { value: v })
    case 'month': {
      const [y, m] = v.split('-').map(Number)
      return t('filters.chip.month', { value: monthLabel(y * 12 + m - 1) })
    }
    case 'range': {
      const [from, to] = v.split('/')
      if (from && to) return t('filters.chip.range', { from: formatDay(from), to: formatDay(to) })
      return from ? t('filters.chip.after', { date: formatDay(from) }) : t('filters.chip.before', { date: formatDay(to) })
    }
    case 'onThisDay':
      return t('filters.chip.onThisDay', { date: dayOfYearLabel(v) })
    case 'kind':
      return t('filters.chip.value', { facet: t('filters.facet.kind'), value: t(`filters.kind.${v as Kind}`) })
    case 'make':
      return t('filters.chip.value', { facet: t('filters.camera.make'), value: v })
    case 'model':
      return t('filters.chip.value', { facet: t('filters.facet.camera'), value: v })
    case 'lens':
      return t('filters.chip.value', { facet: t('filters.facet.lens'), value: v === '' ? t('filters.lens.none') : v })
    case 'place':
      return t('filters.chip.value', {
        facet: t('filters.facet.place'),
        value: v === 'none' || v === 'unnamed' ? t(`places.special.${v}`) : (namesById(data?.place).get(v) ?? (data ? t('places.unknown') : '…')),
      })
    case 'location':
      return t('filters.chip.value', { facet: t('filters.facet.location'), value: t(`filters.location.${v as 'with' | 'without'}`) })
    case 'fileType':
      return t('filters.chip.value', { facet: t('filters.facet.fileType'), value: fileTypeLabel(v) })
    case 'orientation':
      return t('filters.chip.value', { facet: t('filters.facet.orientation'), value: t(`filters.orientation.${v as Orientation}`) })
    case 'album':
      return t('filters.chip.value', {
        facet: t('filters.facet.album'),
        value: data?.album.find((a) => a.id === v)?.name ?? t('filters.album.unknown'),
      })
    case 'uploadedBy':
      return t('filters.chip.value', {
        facet: t('filters.facet.uploadedBy'),
        value: data?.uploadedBy.find((p) => p.id === v)?.name ?? t('filters.unknownPerson'),
      })
  }
}
