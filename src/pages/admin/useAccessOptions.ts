import { useTranslation } from 'react-i18next'

/** The two kinds of access (`LibraryAccess`), in words. */
export function useAccessOptions() {
  const { t } = useTranslation()
  return (['all', 'albums'] as const).map((value) => ({ value, label: t(`admin.shared.access.${value}`) }))
}
