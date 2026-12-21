import i18next from 'i18next'
import { DEFAULT_LOCALE } from './index'

/**
 * The one place dates, numbers and lists are formatted with `Intl`, always in the active locale.
 * Counts in sentences go through ICU (`{count, number}` and plural arguments) instead.
 */
export function activeLocale(): string {
  return i18next.resolvedLanguage ?? DEFAULT_LOCALE
}

export function formatDate(value: number | Date, options: Intl.DateTimeFormatOptions = { dateStyle: 'medium' }): string {
  return new Intl.DateTimeFormat(activeLocale(), options).format(value)
}

export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string {
  return new Intl.NumberFormat(activeLocale(), options).format(value)
}

/** Joins items as a list without a conjunction, e.g. "1 not an image, 2 could not be read". */
export function formatList(items: string[]): string {
  return new Intl.ListFormat(activeLocale(), { style: 'long', type: 'unit' }).format(items)
}

/** "1:05", "12:00:03" */
export function formatDuration(ms: number): string {
  const total = Math.round(ms / 1000)
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = String(total % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`
}
