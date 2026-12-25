import { useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import { useUser } from '../auth/session'
import { useAction } from '../auth/useAction'
import { formatNumber } from '../i18n/format'
import { Panel, ReauthPrompt } from '../pages/account/shared'
import { Button } from '../ui/Button'
import { LoadFailed } from '../ui/Loading'
import { Toggle } from '../ui/Toggle'
import { changeMine, changeServer, refreshMl, useMlProgress, type DeleteScope, type MlWhat } from './api'
import { mlState, useMl } from './state'
import { StopDialog } from './StopDialog'
import type { MlFeature } from './types'
import './ml.css'

/** How often the figures are asked for while the server works. */
const PROGRESS_MS = 5_000
/** And while it has nothing to do: photos may come from another device, or be uploaded and not counted yet. */
const IDLE_MS = 25_000

const dollars = (usd: number) => formatNumber(usd, { style: 'currency', currency: 'USD' })

/** What is being asked about: which feature, for whom, and whether only to delete. */
type Stop = { what: MlWhat; scope: DeleteScope; deleteOnly?: boolean }

/** Smart search, people and text in photos on the Account page: the switches, how far the server is, what it costs, and deleting it all. */
export function MlSection({ uploading }: { uploading: boolean }) {
  const { t } = useTranslation()
  const owner = useUser().role === 'owner'
  const { status, answer } = useMl()
  const act = useAction()
  const [stop, setStop] = useState<Stop | null>(null)
  useMlProgress(PROGRESS_MS, IDLE_MS, uploading)
  // There are no pictures here to wait for, and what the app heard when it started may be old by now.
  useEffect(() => {
    if (mlState.get().status !== 'absent') refreshMl().catch(mlState.failed)
  }, [])

  if (status === 'failed') {
    return (
      <Panel id="account-ml" title={t('ml.account.title')}>
        <LoadFailed message={t('ml.account.failed')} onRetry={() => void refreshMl().catch(() => {})} />
      </Panel>
    )
  }
  if (!answer || !(answer.search.available || answer.people.available || answer.text?.available)) return null
  const { search, people, text } = answer
  const searchOn = search.on ?? search.state !== 'off'
  // Without the owner's switch in the answer: off although the user has it on means that the owner turned it off.
  const peopleOn = people.on ?? (people.state !== 'off' || !people.onForMe)
  const textOn = !!text && (text.on ?? text.state !== 'off')
  const running = [search.available && searchOn && search, people.available && peopleOn && people, text?.available && textOn && text].filter((f) => !!f)
  const paused = running.some((f) => f.state === 'paused')
  const pausable = running.some((f) => f.state === 'waiting' || f.state === 'preparing' || f.state === 'indexing')

  /** On at once; off goes through the dialog, which offers to delete. */
  const turnOn = (key: string, send: () => Promise<void>) => {
    if (!act.pending) void act.run(send, key)
  }
  const needsOk = (feature: MlFeature, what: MlWhat) =>
    owner &&
    feature.state === 'needs_ok' && (
      <div className="inline-alert">
        <p>{feature.costEstimateUsd === null ? t('ml.account.askUnknown') : t('ml.account.ask', { cost: dollars(feature.costEstimateUsd) })}</p>
        <div className="row-actions">
          <Button variant="primary" onClick={() => void act.run(() => changeServer({ continue: what }), what)} {...act.button(what)}>
            {t('ml.account.continue')}
          </Button>
          <Button onClick={() => setStop({ what, scope: 'server' })} disabled={act.pending}>
            {t('ml.account.turnOff')}
          </Button>
        </div>
      </div>
    )

  return (
    <Panel id="account-ml" title={t('ml.account.title')}>
      <p className="panel-lead">{t('ml.account.lead')}</p>
      {act.reauth && <ReauthPrompt />}
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      {search.available && (
        <Feature
          control={
            owner ? (
              <Toggle
                label={t('ml.account.search')}
                checked={searchOn}
                onChange={(on) => (on ? turnOn('search', () => changeServer({ search: true })) : setStop({ what: 'search', scope: 'server' }))}
              />
            ) : (
              <h3>{t('ml.account.search')}</h3>
            )
          }
          hint={owner ? t('ml.account.searchHint') : searchOn ? t('ml.account.searchHintMember') : t('ml.account.searchOffByOwner')}
        >
          {searchOn && <Status feature={search} owner={owner} />}
          {needsOk(search, 'search')}
        </Feature>
      )}
      {/* Off until the owner turns it on, so a member hears of it only then. */}
      {text?.available && (owner || textOn) && (
        <Feature
          control={
            owner ? (
              <Toggle
                label={t('ml.account.text')}
                checked={textOn}
                onChange={(on) => (on ? turnOn('text', () => changeServer({ text: true })) : setStop({ what: 'text', scope: 'server' }))}
              />
            ) : (
              <h3>{t('ml.account.text')}</h3>
            )
          }
          hint={t('ml.account.textHint')}
        >
          {textOn && <Status feature={text} owner={owner} />}
          {needsOk(text, 'text')}
        </Feature>
      )}
      {people.available && owner && (
        <Feature
          control={
            <Toggle
              label={t('ml.account.peopleServer')}
              checked={peopleOn}
              onChange={(on) => (on ? turnOn('people', () => changeServer({ people: true })) : setStop({ what: 'people', scope: 'server' }))}
            />
          }
          hint={t('ml.account.peopleServerHint')}
          experimental
        >
          {needsOk(people, 'people')}
        </Feature>
      )}
      {people.available && (!owner || peopleOn) && (
        <Feature
          control={
            peopleOn ? (
              <Toggle
                label={t('ml.account.peopleMine')}
                checked={people.onForMe}
                onChange={(on) => (on ? turnOn('mine', () => changeMine(true)) : setStop({ what: 'people', scope: 'me' }))}
              />
            ) : (
              <h3>{t('ml.account.peopleMine')}</h3>
            )
          }
          hint={peopleOn ? t('ml.account.peopleMineHint') : t('ml.account.peopleOffByOwner')}
          experimental={!owner}
        >
          {peopleOn && people.onForMe && <Status feature={people} owner={owner} />}
        </Feature>
      )}
      {owner && (paused || pausable) && (
        <>
          <div className="panel-actions">
            <Button onClick={() => void act.run(() => changeServer({ paused: !paused }), 'pause')} {...act.button('pause')}>
              {paused ? t('ml.account.resume') : t('ml.account.pause')}
            </Button>
          </div>
          <p className="field-hint">{t('ml.account.pauseHint')}</p>
        </>
      )}
      {(owner || people.available) && (
        <>
          <h3>{t('ml.account.deleteTitle')}</h3>
          <p className="field-hint">{t('ml.account.deleteHint')}</p>
          <div className="panel-actions">
            {owner && search.available && (
              <Button onClick={() => setStop({ what: 'search', scope: 'server', deleteOnly: true })}>{t('ml.account.deleteSearch')}</Button>
            )}
            {owner && text?.available && (
              <Button onClick={() => setStop({ what: 'text', scope: 'server', deleteOnly: true })}>{t('ml.account.deleteText')}</Button>
            )}
            {people.available && (
              <Button onClick={() => setStop({ what: 'people', scope: 'me', deleteOnly: true })}>{t('ml.account.deletePeopleMine')}</Button>
            )}
            {owner && people.available && (
              <Button onClick={() => setStop({ what: 'people', scope: 'server', deleteOnly: true })}>{t('ml.account.deletePeopleAll')}</Button>
            )}
          </div>
        </>
      )}
      {stop && <StopDialog {...stop} onClose={() => setStop(null)} />}
    </Panel>
  )
}

type FeatureProps = { control: ReactNode; hint: string; experimental?: boolean; children?: ReactNode }

function Feature({ control, hint, experimental = false, children }: FeatureProps) {
  const { t } = useTranslation()
  return (
    <div className="ml-feature">
      <div className="ml-feature__head">
        {control}
        {experimental && <span className="badge">{t('ml.account.experimental')}</span>}
      </div>
      <p className="field-hint">{hint}</p>
      {children}
    </div>
  )
}

/** How far the server is with the caller's photos, and for the owner what that costs. */
function Status({ feature, owner }: { feature: MlFeature; owner: boolean }) {
  const { t } = useTranslation()
  const { state, done, total, failed, costSoFarUsd: cost, costEstimateUsd: left, secondsLeft } = feature
  if (state === 'off') return null
  const working = state !== 'idle' && total > 0
  const facts = [
    failed > 0 && t('ml.account.failedCount', { count: failed }),
    state === 'indexing' && secondsLeft !== null && t('ml.account.timeLeft', { minutes: Math.max(1, Math.round(secondsLeft / 60)) }),
    cost !== null && cost > 0 && (cost < 0.01 ? t('ml.account.costLess', { cost: dollars(0.01) }) : t('ml.account.cost', { cost: dollars(cost) })),
    state !== 'needs_ok' && left !== null && left >= 0.01 && t('ml.account.costLeft', { cost: dollars(left) }),
  ].filter((fact) => !!fact)
  return (
    <div className="ml-status">
      <p>
        {/* What it is doing is announced; not every photo. */}
        <span role="status">{state === 'needs_ok' && !owner ? t('ml.account.state.needsOwner') : t(`ml.account.state.${state}`)}</span>
        {total > 0 && <> · {t('ml.account.progress', { done, total })}</>}
      </p>
      {working && <progress value={done} max={total} aria-label={t('ml.account.progressLabel')} />}
      {facts.length > 0 && <p className="field-hint">{facts.join(' ')}</p>}
    </div>
  )
}
