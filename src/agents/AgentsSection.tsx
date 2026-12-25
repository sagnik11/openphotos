import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/agents'
import { isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import { useUser } from '../auth/session'
import { useAction } from '../auth/useAction'
import { formatDate } from '../pages/account/format'
import { CopyLink, Panel, ReauthPrompt } from '../pages/account/shared'
import { Button } from '../ui/Button'
import { LoadFailed } from '../ui/Loading'
import { Toggle } from '../ui/Toggle'
import { disconnect, getAgents, switchAgents, wordOf, type Agents, type Connection } from './api'
import './agents.css'

/** "Connected apps" on the Account page: how to connect Claude, what is connected, and for the owner the switch. `onShown` learns whether there is anything to see. */
export function AgentsSection({ onShown }: { onShown?: (shown: boolean) => void }) {
  const { t } = useTranslation()
  const owner = useUser().role === 'owner'
  const act = useAction()
  const [agents, setAgents] = useState<Agents | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [status, setStatus] = useState('')

  const load = useCallback(async () => {
    try {
      setAgents(await getAgents())
      setFailed(null)
    } catch (error) {
      // An older server does not have it.
      const missing = isApiError(error) && error.status === 404
      if (missing) setAgents(null)
      setFailed(missing ? null : errorText(t, error))
    }
  }, [t])
  useEffect(() => {
    void load()
  }, [load])
  const shown = !!failed || !!agents?.available
  useEffect(() => onShown?.(shown), [onShown, shown])

  if (failed) {
    return (
      <Panel id="account-agents" title={t('agents.title')}>
        <LoadFailed inline message={t('agents.failed', { reason: failed })} onRetry={() => void load()} />
      </Panel>
    )
  }
  if (!agents?.available) return null
  const { on, url, connections } = agents

  const nameOf = (row: Connection) => row.name ?? row.site
  const end = async (row: Connection) => {
    if (!(await act.run(() => disconnect(row.id), row.id))) return
    setAgents((now) => now && { ...now, connections: now.connections.filter((c) => c.id !== row.id) })
    setStatus(t('agents.disconnected', { name: nameOf(row) }))
  }
  const change = (next: boolean) => {
    if (!act.pending) void act.run(async () => setAgents(await switchAgents(next)), 'switch')
  }

  return (
    <Panel id="account-agents" title={t('agents.title')}>
      <p className="panel-lead">{t('agents.lead')}</p>
      {act.reauth && <ReauthPrompt />}
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      {!on && !owner && <p>{t('agents.offByOwner')}</p>}
      {connections.length > 0 && (
        <ul className="row-list">
          {connections.map((row) => (
            <li key={row.id}>
              <div className="row-main">
                <strong>{nameOf(row)}</strong>
                {!row.known && <span className="row-sub">{t('agents.from', { site: row.site })}</span>}
                <span className="row-sub">{row.permissions.map((p) => t(`agents.permission.${wordOf(p)}.name`)).join(' ')}</span>
                <span className="row-sub">
                  {t('agents.connected', { date: formatDate(row.connectedAt) })}
                  {' · '}
                  {row.lastUsedAt ? t('agents.used', { date: formatDate(row.lastUsedAt) }) : t('agents.neverUsed')}
                </span>
              </div>
              <Button aria-label={t('agents.disconnectNamed', { name: nameOf(row) })} onClick={() => void end(row)} {...act.button(row.id)} busyText={t('agents.disconnecting')}>
                {t('agents.disconnect')}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {connections.length > 0 && on && agents.permissions.length > 1 && <p className="field-hint">{t('agents.changeIt')}</p>}
      {on && (
        <details className="connect-how" open={connections.length === 0}>
          <summary>{t('agents.how.title')}</summary>
          <CopyLink label={t('agents.how.address')} link={url} />
          <ul>
            <li>{t('agents.how.claude')}</li>
            <li>
              {t('agents.how.code')} <code>{`claude mcp add --transport http openphotos ${url}`}</code>
            </li>
          </ul>
          <p>{t('agents.how.then')}</p>
          <p className="field-hint">{t('agents.how.sent')}</p>
        </details>
      )}
      {owner && (
        <>
          <Toggle label={t('agents.switch')} checked={on} onChange={change} />
          <p className="field-hint">{t('agents.switchHint')}</p>
        </>
      )}
      <p role="status" className="sr-only">
        {status}
      </p>
    </Panel>
  )
}
