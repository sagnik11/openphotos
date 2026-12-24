import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import { useAuth } from '../auth/session'
import { Button } from '../ui/Button'
import { returnFocus } from '../ui/returnFocus'
import { answerNotice } from './api'
import { searchWorks, useMl } from './state'
import { StopDialog } from './StopDialog'
import './ml.css'

/**
 * Tells each user once that the server looks at their photos, and how to say no (section 6 of the design). It lies over
 * the foot of the page: nothing moves when it comes or goes, and the app stays usable.
 */
export function MlNotice() {
  const { t } = useTranslation()
  const { state: auth } = useAuth()
  const ml = useMl()
  const [closed, setClosed] = useState(false)
  const [stopping, setStopping] = useState(false)
  const { answer } = ml
  if (!answer || auth.status !== 'signed-in') return null
  const { people, notice } = answer
  const owner = auth.user.role === 'owner'
  const search = searchWorks(ml)
  const withPeople = people.available && people.on !== false && people.onForMe && people.state !== 'off'
  // While its dialog is open it stays: turning people off changes what it would say.
  if (!stopping && (closed || notice.answered || (!search && !withPeople))) return null

  /** Hidden at once. When the server did not hear of it, the notice is back with the next visit. */
  const answered = () => {
    setClosed(true)
    setStopping(false)
    answerNotice(notice.version).catch(() => {})
    queueMicrotask(returnFocus)
  }
  const both = search && withPeople
  return (
    <section className="ml-notice" aria-labelledby="ml-notice-title">
      <div>
        <h2 id="ml-notice-title">{both ? t('ml.notice.titleBoth') : search ? t('ml.notice.titleSearch') : t('ml.notice.titlePeople')}</h2>
        <p>{both ? t('ml.notice.both') : search ? t('ml.notice.search') : t('ml.notice.people')}</p>
        {withPeople && <p>{t('ml.notice.biometric')}</p>}
        <p>
          {withPeople && t('ml.notice.off.people')}
          {both && ` ${owner ? t('ml.notice.off.alsoSearch') : t('ml.notice.off.alsoSearchMember')}`}
          {!withPeople && (owner ? t('ml.notice.off.search') : t('ml.notice.off.searchMember'))}
        </p>
      </div>
      <div className="ml-notice__actions">
        {withPeople && <Button onClick={() => setStopping(true)}>{t('ml.notice.stopPeople')}</Button>}
        <Button variant="primary" onClick={answered}>
          {both ? t('ml.notice.keepBoth') : t('ml.notice.keep')}
        </Button>
      </div>
      {stopping && <StopDialog what="people" scope={owner ? 'server' : 'me'} onClose={() => setStopping(false)} onStopped={answered} />}
    </section>
  )
}
