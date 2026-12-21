import { useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../../auth/session'
import { Button } from '../../ui/Button'

/** The server wants a fresher session (owner and admin routes, passkey changes): offer to sign in again. */
export function ReauthPrompt() {
  const { t } = useTranslation()
  const { requireReauth } = useAuth()
  return (
    <div className="inline-alert" role="alert">
      <p>{t('reauth.body')}</p>
      <Button variant="primary" onClick={requireReauth}>
        {t('reauth.action')}
      </Button>
    </div>
  )
}

/** A card of the account and admin screens. */
export function Panel({ title, id, children }: { title: string; id: string; children: ReactNode }) {
  return (
    <section className="panel" aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      {children}
    </section>
  )
}

/** A link shown once (invite, reset) with a button that copies it. */
export function CopyLink({ link, label }: { link: string; label: string }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link)
      setCopied(true)
    } catch {
      // Clipboard access can be refused; selecting the text lets the user copy it by hand.
      input.current?.select()
      setCopied(false)
    }
  }
  return (
    <div className="copy-link">
      <label>
        <span>{label}</span>
        <input ref={input} className="input" readOnly value={link} onFocus={(e) => e.currentTarget.select()} />
      </label>
      <Button onClick={() => void copy()}>{t('link.copy')}</Button>
      <span role="status" className="copy-status">
        {copied ? t('link.copied') : ''}
      </span>
    </div>
  )
}
