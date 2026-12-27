import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import { Button } from '../ui/Button'
import { returnFocus } from '../ui/returnFocus'
import { answerSharedNotice, type SharedLibrary } from './library'
import '../ml/ml.css'

/**
 * Tells each member once that everyone here sees everyone's photos, and again when the places are shown too. It lies
 * over the foot of the page like the notice about smart search, which waits until this one was answered.
 */
export function SharedNotice({ library, onAnswered }: { library: SharedLibrary; onAnswered: () => void }) {
  const { t } = useTranslation()
  /** Hidden at once. When the server did not hear of it, the notice is back with the next visit. */
  const answer = () => {
    answerSharedNotice().catch(() => {})
    onAnswered()
    queueMicrotask(returnFocus)
  }
  return (
    <section className="ml-notice" aria-labelledby="shared-notice-title">
      <div>
        <h2 id="shared-notice-title">{t('ml.sharedLibrary.title')}</h2>
        <p>{t('ml.sharedLibrary.body')}</p>
        <p>{library.locations ? t('ml.sharedLibrary.located') : t('ml.sharedLibrary.unlocated')}</p>
        <p>{t('ml.sharedLibrary.own')}</p>
        <p>{t('ml.sharedLibrary.apps')}</p>
      </div>
      <div className="ml-notice__actions">
        <Button variant="primary" onClick={answer}>
          {t('ml.sharedLibrary.ok')}
        </Button>
      </div>
    </section>
  )
}
