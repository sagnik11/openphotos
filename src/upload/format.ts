import { i18n } from '../i18n'
import { formatNumber } from '../i18n/format'

/** "12.4 MB", in the active locale. Decimal units, as file managers and servers report them. */
export function formatBytes(bytes: number): string {
  const units = [
    ['byte', 1],
    ['kilobyte', 1e3],
    ['megabyte', 1e6],
    ['gigabyte', 1e9],
    ['terabyte', 1e12],
  ] as const
  let index = 0
  while (index < units.length - 1 && bytes >= units[index + 1][1]) index++
  const [unit, size] = units[index]
  const value = bytes / size
  return formatNumber(value, {
    style: 'unit',
    unit,
    unitDisplay: 'short',
    maximumFractionDigits: index === 0 || value >= 100 ? 0 : 1,
  })
}

/** "3.2 MB/s". */
export function formatSpeed(bytesPerSecond: number): string {
  const value = formatBytes(bytesPerSecond)
  return i18n.t('upload.perSecond', { value })
}

/** "about 2 minutes left", rounded so it does not flicker. */
export function formatEta(seconds: number): string {
  if (seconds < 60) return i18n.t('upload.eta.seconds', { count: Math.max(1, Math.round(seconds / 5) * 5) })
  if (seconds < 3600) return i18n.t('upload.eta.minutes', { count: Math.round(seconds / 60) })
  return i18n.t('upload.eta.hours', { count: Math.round(seconds / 360) / 10 })
}
