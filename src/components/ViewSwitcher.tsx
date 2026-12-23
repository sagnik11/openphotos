import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { ViewMode } from '../filters/viewMode'
import { Menu } from '../ui/Menu'
import { SegmentedControl } from '../ui/SegmentedControl'
import { Icon } from './Icon'
import './ViewSwitcher.css'

type Option = ViewMode | 'map'

const ICONS: Record<Option, string> = {
  timeline: 'view-timeline',
  list: 'view-list',
  bento: 'view-bento',
  map: 'map',
}

type Props = {
  value: ViewMode | 'map'
  onChange: (next: ViewMode) => void
  /** Goes to the map of the same photos; leave out where there is none (Favorites), and say why in `mapHint`. */
  onMap?: () => void
  mapHint?: string
}

/**
 * The view switcher (04-browse-sort-filter.md section 3.1): Timeline, List, Bento and Map as a radio group, and
 * as one button with a menu on phones. Map is a route of its own, so arrows only move focus to it (Enter or a click
 * goes there). Favorites has no map: there it is shown disabled, with why. Graph joins them when it is built (OP-058).
 */
export function ViewSwitcher({ value, onChange, onMap, mapHint }: Props) {
  const { t } = useTranslation()
  // The choice shows at once, as the filter bar's do: the URL follows a moment later, and a second click made in
  // between must be compared with what was just chosen, not with the view still on screen.
  const [chosen, setChosen] = useState({ from: value, to: value })
  if (chosen.from !== value) setChosen({ from: value, to: value })
  const current = chosen.from === value ? chosen.to : value
  const options = (['timeline', 'list', 'bento', 'map'] as const).map((option) => {
    const hint = option === 'map' && !onMap && value !== 'map' ? mapHint : undefined
    return {
      value: option as Option,
      label: t(`views.${option}`),
      icon: <Icon name={ICONS[option]} />,
      disabled: hint !== undefined,
      manual: option === 'map',
      hint,
    }
  })
  const choose = (next: Option) => {
    if (next === current) return
    if (next === 'map') return onMap?.()
    setChosen({ from: value, to: next })
    onChange(next)
  }
  return (
    <>
      <SegmentedControl<Option> aria-label={t('views.label')} className="view-switcher" value={current} onChange={choose} options={options} />
      <Menu
        className="view-menu"
        label={t('views.current', { view: t(`views.${current}`) })}
        align="end"
        items={options.map((o) => ({
          id: o.value,
          label: o.hint ? `${o.label} (${o.hint})` : o.label,
          icon: o.icon,
          disabled: o.disabled,
          checked: o.value === current,
          onSelect: () => choose(o.value),
        }))}
      />
    </>
  )
}
