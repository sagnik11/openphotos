import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import { Button } from '../ui/Button'
import { getPhotoText } from './api'
import './ml.css'

type State = { id: string; text: string | null; failed: boolean; copied: boolean }
const nothing = (id: string): State => ({ id, text: null, failed: false, copied: false })

/**
 * The words that were read in the user's own photo, in the viewer's info panel. Most photos have none: then there is
 * nothing here. They are asked for each time, and kept nowhere.
 */
export default function PhotoText({ assetId }: { assetId: string }) {
  const { t } = useTranslation()
  const [state, setState] = useState<State>(nothing(assetId))
  const [attempt, setAttempt] = useState(0)
  const words = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    const controller = new AbortController()
    getPhotoText(assetId, controller.signal).then(
      (text) => setState({ ...nothing(assetId), text }),
      () => controller.signal.aborted || setState({ ...nothing(assetId), failed: true }),
    )
    return () => controller.abort()
  }, [assetId, attempt])

  const { text, failed, copied } = state.id === assetId ? state : nothing(assetId)
  if (!text && !failed) return null
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text!)
      setState((s) => ({ ...s, copied: true }))
    } catch {
      // Clipboard access can be refused; selecting the text lets the user copy it by hand.
      if (words.current) window.getSelection()?.selectAllChildren(words.current)
    }
  }
  return (
    <section className="photo-text" aria-labelledby="photo-text-title">
      <h4 id="photo-text-title">{t('ml.text.title')}</h4>
      {failed ? (
        <p className="info-note">
          {t('ml.text.failed')}{' '}
          <Button variant="ghost" onClick={() => setAttempt((n) => n + 1)}>
            {t('error.retry')}
          </Button>
        </p>
      ) : (
        <>
          {/* A long text scrolls, so the keyboard has to reach it. */}
          <p
            ref={words}
            className="photo-text__words"
            tabIndex={0}
            role="group"
            aria-labelledby="photo-text-title"
            // Its beginning and end, not the first and last photo.
            onKeyDown={(e) => (e.key === 'Home' || e.key === 'End') && e.stopPropagation()}
          >
            {text}
          </p>
          <div className="photo-text__copy">
            <Button onClick={() => void copy()}>{t('ml.text.copy')}</Button>
            <span role="status" className="info-note">
              {copied ? t('ml.text.copied') : ''}
            </span>
          </div>
        </>
      )}
    </section>
  )
}
