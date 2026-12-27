import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation } from 'react-router'
import '../i18n/agents'
import { isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import { useUser } from '../auth/session'
import { useAction } from '../auth/useAction'
import { ReauthPrompt } from '../pages/account/shared'
import { AuthLayout } from '../pages/auth/AuthLayout'
import { useSharedLibrary } from '../sharing/library'
import { Button } from '../ui/Button'
import { CheckField } from '../ui/Form'
import { Loading, LoadFailed } from '../ui/Loading'
import { answerConnect, getAgents, inspectConnect, wordOf, type Asking, type Permission } from './api'
import { browser } from './browser'
import './agents.css'

/** Why it cannot go on. What the service or the app says about it is never shown: anybody can put it into a link. */
type Problem = 'off' | 'busy' | 'app' | 'over' | 'request'
const PROBLEMS: Record<string, Problem> = { off: 'off', busy: 'busy', invalid_client: 'app' }

/** Where the answer goes. `example:` is no site, whatever stands behind it in the address. */
function SendsTo({ to }: { to: string | null }) {
  const { t } = useTranslation()
  if (to === null) return t('agents.connect.thisComputer')
  return to.endsWith(':') ? t('agents.connect.sendsToProgram', { kind: to }) : t('agents.connect.sendsTo', { site: to })
}

/** Sent to the service and back again within this time: it does not see the session. Without this it would go round for ever. */
const ROUND_MS = 5_000
const SENT = 'openphotos.connect'

/**
 * `/connect`: an app asks to be connected. The sign-in service sends the browser here
 *  - with the app's own request, when nobody was signed in. `AuthGate` has asked for the sign-in, so back it goes;
 *  - with that request signed (`sig`): the question;
 *  - with `error`: why not.
 */
export function ConnectPage() {
  const { search } = useLocation()
  const params = new URLSearchParams(search)
  const error = params.get('error')
  if (error !== null) return <Refused problem={PROBLEMS[error] ?? 'request'} />
  if (params.has('sig')) return <Question key={search} query={search.slice(1)} />
  return params.has('client_id') ? <BackToService query={search} /> : <Refused problem="request" />
}

function Refused({ problem }: { problem: Problem }) {
  const { t } = useTranslation()
  return (
    <AuthLayout title={t('agents.connect.refusedTitle')} lead={t(`agents.connect.refused.${problem}`)}>
      <Link className="auth-link" to="/">
        {t('agents.connect.toPhotos')}
      </Link>
    </AuthLayout>
  )
}

function BackToService({ query }: { query: string }) {
  const { t } = useTranslation()
  const [goingRound] = useState(() => Date.now() - Number(sessionStorage.getItem(SENT) ?? 0) < ROUND_MS)
  useEffect(() => {
    if (goingRound) return
    sessionStorage.setItem(SENT, String(Date.now()))
    browser.replace(`/api/auth/oauth2/authorize${query}`)
  }, [goingRound, query])
  if (goingRound) return <Refused problem="request" />
  return (
    <AuthLayout title={t('agents.connect.title')}>
      <Loading shape="rows" label={t('agents.connect.loading')} />
    </AuthLayout>
  )
}

type Asked = { asking: Asking; offered: Permission[] }

function Question({ query }: { query: string }) {
  const { t } = useTranslation()
  const [asked, setAsked] = useState<Asked | null>(null)
  const [refused, setRefused] = useState<Problem | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let live = true
    sessionStorage.removeItem(SENT)
    Promise.all([inspectConnect(query), getAgents()]).then(
      ([asking, server]) => live && setAsked({ asking, offered: asking.permissions.filter((p) => server.permissions.includes(p)) }),
      (error: unknown) => {
        if (!live) return
        if (isApiError(error) && error.code === 'connect_off') setRefused('off')
        else if (isApiError(error) && !error.network && error.status < 500 && error.status !== 429 && error.status !== 401) setRefused('over')
        else setFailed(errorText(t, error))
      },
    )
    return () => {
      live = false
    }
  }, [query, attempt, t])

  if (refused) return <Refused problem={refused} />
  if (asked && !asked.offered.length) return <Refused problem="request" />
  if (asked) return <Ask {...asked} query={query} onRefused={setRefused} />
  return (
    <AuthLayout title={t('agents.connect.title')}>
      {failed ? (
        <LoadFailed
          inline
          message={failed}
          onRetry={() => {
            setFailed(null)
            setAttempt((n) => n + 1)
          }}
        />
      ) : (
        <Loading shape="rows" label={t('agents.connect.loading')} />
      )}
    </AuthLayout>
  )
}

function Ask({ asking, offered, query, onRefused }: Asked & { query: string; onRefused: (problem: Problem) => void }) {
  const { t } = useTranslation()
  const user = useUser()
  const act = useAction()
  const [leaving, setLeaving] = useState(false)
  // Changing things is never ticked for anybody.
  const [chosen, setChosen] = useState<Permission[]>(() => (offered.length === 1 ? offered : offered.filter((p) => p === 'photos.read')))
  const name = asking.name ?? asking.site
  const library = useSharedLibrary()

  const answer = (permissions: Permission[] | null) =>
    act.run(
      async () => {
        let to: string
        try {
          to = await answerConnect(query, permissions, asking.stays)
        } catch (error) {
          // The question is good for ten minutes.
          if (isApiError(error) && (error.status === 400 || error.status === 404)) return onRefused(error.code === 'connect_off' ? 'off' : 'over')
          throw error
        }
        setLeaving(true)
        browser.go(to)
      },
      permissions ? 'yes' : 'no',
    )

  return (
    <AuthLayout title={t('agents.connect.ask', { name })} lead={t('agents.connect.onlyIfYou')} wide>
      {!asking.known && (
        <div className="inline-alert" role="alert">
          <p>{t('agents.connect.unknown', { name, site: asking.site })}</p>
        </div>
      )}
      <h2 id="connect-may">{t('agents.connect.may')}</h2>
      {offered.length === 1 ? (
        <p>
          <strong>{t(`agents.permission.${wordOf(offered[0]!)}.name`)}</strong> {t(`agents.permission.${wordOf(offered[0]!)}.body`)}
        </p>
      ) : (
        <div role="group" aria-labelledby="connect-may">
          {offered.map((permission) => (
            <CheckField
              key={permission}
              checked={chosen.includes(permission)}
              onChange={(event) => {
                const { checked } = event.target
                setChosen((now) => offered.filter((p) => (p === permission ? checked : now.includes(p))))
              }}
              label={
                <>
                  <strong>{t(`agents.permission.${wordOf(permission)}.name`)}</strong> {t(`agents.permission.${wordOf(permission)}.body`)}
                </>
              }
            />
          ))}
        </div>
      )}
      <p>{t('agents.connect.never')}</p>
      <h2>{t('agents.connect.know')}</h2>
      <ul className="connect-facts">
        {library?.on && <li>{library.locations ? t('agents.connect.everyoneLocated') : t('agents.connect.everyone')}</li>}
        {library === null && <li>{t('agents.connect.maybeEveryone')}</li>}
        <li>{asking.known ? t('agents.connect.anthropic') : t('agents.connect.elsewhere', { site: asking.site })}</li>
        <li>
          <SendsTo to={asking.sendsTo} />
        </li>
        <li>{asking.stays ? t('agents.connect.stays') : t('agents.connect.once')}</li>
        <li>{t('agents.connect.account', { email: user.email })}</li>
      </ul>
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      {/* Signed in long ago. The sign-in comes back to this very question. */}
      {act.reauth && <ReauthPrompt />}
      <div className="connect-actions">
        <Button variant="primary" size="lg" onClick={() => void answer(chosen)} {...act.button('yes')} disabled={!chosen.length || leaving || act.pending || library === undefined}>
          {t('agents.connect.yes')}
        </Button>
        <Button size="lg" onClick={() => void answer(null)} {...act.button('no')} disabled={leaving || act.pending}>
          {t('action.cancel')}
        </Button>
      </div>
      <p role="status" className="panel-status">
        {leaving ? t('agents.connect.leaving') : ''}
      </p>
    </AuthLayout>
  )
}
