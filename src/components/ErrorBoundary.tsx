import { Component, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useLocation } from 'react-router'
import { Button } from '../ui/Button'
import { Icon } from './Icon'

/**
 * The page's code did not arrive (offline, or a new version replaced the files). Browsers may remember a failed module,
 * so only a reload asks for it again.
 */
const isLoadFailure = (error: Error) =>
  /dynamically imported module|importing a module script failed|unable to preload css/i.test(error.message)

function Recovery({ error, onRetry }: { error: Error; onRetry: () => void }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState('')
  const details = `${error.name}: ${error.message}\n${error.stack ?? ''}`
  async function copy() {
    try {
      await navigator.clipboard.writeText(details)
      setCopied(t('error.copied'))
    } catch {
      setCopied(t('error.copyFailed'))
    }
  }
  if (isLoadFailure(error)) {
    return (
      <div className="empty" role="alert">
        <Icon name="warning" />
        <h2>{t('error.pageTitle')}</h2>
        <p>{t('error.pageBody')}</p>
        <Button variant="primary" onClick={() => window.location.reload()}>
          {t('error.reload')}
        </Button>
      </div>
    )
  }
  return (
    <div className="empty" role="alert">
      <Icon name="search" />
      <h2>{t('error.title')}</h2>
      <p>{t('error.body')}</p>
      <div className="recovery-actions">
        <Button onClick={onRetry}>{t('error.retry')}</Button>
        <Button onClick={() => window.location.reload()}>{t('error.reload')}</Button>
        <a href="/">{t('action.goPhotos')}</a>
        <Button onClick={copy}>{t('error.copy')}</Button>
      </div>
      {copied && <p role="status">{copied}</p>}
    </div>
  )
}

export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null }
  static getDerivedStateFromError(error: Error) {
    return { error }
  }
  render() {
    const { error } = this.state
    return error ? <Recovery error={error} onRetry={() => this.setState({ error: null })} /> : this.props.children
  }
}

/** One boundary per route; navigating to another path starts it afresh. */
export function RouteBoundary({ children }: { children: ReactNode }) {
  const { pathname } = useLocation()
  return <ErrorBoundary key={pathname}>{children}</ErrorBoundary>
}
