import { useTranslation } from 'react-i18next'
import { useAuth } from '../auth/session'
import type { StorageProblem } from '../upload/engine'

export function useIsOwner(): boolean {
  const { state } = useAuth()
  return state.status === 'signed-in' && state.user.role === 'owner'
}

/** What is wrong with the bucket and what that means, for the owner or for someone who has to ask them. */
export function useStorageText() {
  const { t } = useTranslation()
  const who = useIsOwner() ? 'owner' : 'other'
  return (problem: StorageProblem) =>
    problem === 'not_connected'
      ? { title: t('noBucket.title'), body: t(`noBucket.${who}`) }
      : { title: t('noBucket.unreadable.title'), body: t(`noBucket.unreadable.${who}`) }
}
