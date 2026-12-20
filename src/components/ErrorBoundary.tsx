import { Component, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { Icon } from './Icon'

function Recovery({ error, onRetry }: { error: Error; onRetry: () => void }) {
  const [copied, setCopied] = useState('')
  const details = `${error.name}: ${error.message}\n${error.stack ?? ''}`
  async function copy() {
    try {
      await navigator.clipboard.writeText(details)
      setCopied('Error details copied')
    } catch {
      setCopied('Couldn’t copy the details')
    }
  }
  return (
    <div className="empty" role="alert">
      <Icon name="search" />
      <h2>Something went wrong</h2>
      <p>This page hit an unexpected problem. Your photos are stored on this device and are not affected.</p>
      <div className="recovery-actions">
        <button onClick={onRetry}>Try again</button>
        <button onClick={() => window.location.reload()}>Reload</button>
        <a href="/">Go to Photos</a>
        <button onClick={copy}>Copy error details</button>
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
