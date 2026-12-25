import type { TFunction } from 'i18next'
import type { FacetsAnswer } from '../filters/facets'
import { fileTypeLabel, type ChipSpec, type Kind, type Orientation } from '../filters/model'
import { formatDate } from '../i18n/format'
import { namesById } from '../places/tree'
import { monthLabel } from '../timeline/labels'

const formatDay = (date: string) => {
  const [y, m, d] = date.split('-').map(Number)
  const at = new Date(0)
  at.setUTCFullYear(y, m - 1, d)
  return formatDate(at, { dateStyle: 'medium', timeZone: 'UTC' })
}

export const dayOfYearLabel = (value: string) => {
  const [m, d] = value.split('-').map(Number)
  return formatDate(Date.UTC(2000, m - 1, d), { day: 'numeric', month: 'long', timeZone: 'UTC' })
}

/** A chip's text: "Type: Video", "Month: June 2024", "Camera: 5 selected". */
export function chipLabel(chip: ChipSpec, t: TFunction, data: FacetsAnswer['facets'] | null): string {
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
    case 'person':
      return t('filters.chip.value', { facet: t('filters.facet.people'), value: data ? (data.people?.find((p) => p.id === v)?.name ?? t('filters.unnamedPerson')) : '…' })
    case 'tag':
      return t('filters.chip.value', { facet: t('filters.tag'), value: data ? (data.tags?.find((tag) => tag.id === v)?.name ?? t('filters.unknownTag')) : '…' })
  }
}
