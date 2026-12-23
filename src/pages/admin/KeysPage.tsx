import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  abandonRotation,
  confirmKit,
  confirmRotation,
  deletePreviousKey,
  fetchKeyStatus,
  fetchKitChallenge,
  finishRotation,
  prepareRotation,
  type KeyStatus,
  type ProcessKeys,
  type ShownKit,
} from '../../auth/api'
import { errorText, needsReauth } from '../../auth/errors'
import { useAction } from '../../auth/useAction'
import { Button } from '../../ui/Button'
import { CheckField } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { formatDate } from '../account/format'
import { Panel, ReauthPrompt } from '../account/shared'
import { KitGroupsForm } from '../auth/KitGroupsForm'
import { KitSheet } from '../auth/KitSheet'
import { externalStep } from './rotationSteps'

const KEYS_INIT = 'docker run --rm --network none openphotos-server openphotos keys init'

type SectionProps = {
  status: KeyStatus
  reload: () => Promise<void>
  /** Shows a sentence at the top once something is done. */
  done: (message: string) => void
  onReauth: () => void
}

/**
 * The owner's keys: which master key is in use, whether they still have its recovery kit, and replacing it. Nothing here
 * starts by itself, and the server refuses every step that is not safe yet (`openphotos.keys.rotation`).
 */
export function KeysPage() {
  const { t } = useTranslation()
  const [status, setStatus] = useState<KeyStatus | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reauth, setReauth] = useState(false)
  const [message, setMessage] = useState('')

  const reload = useCallback(async () => {
    try {
      setStatus(await fetchKeyStatus())
      setLoadError(null)
      setReauth(false)
    } catch (error) {
      if (needsReauth(error)) setReauth(true)
      else setLoadError(errorText(t, error))
    }
  }, [t])

  useEffect(() => {
    void reload()
  }, [reload])

  const section = status && { status, reload, done: setMessage, onReauth: () => setReauth(true) }
  return (
    <section className="content settings-page">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('admin.eyebrow')}</p>
          <h1>{t('admin.keys.title')}</h1>
        </div>
      </div>
      {reauth && <ReauthPrompt />}
      <p role="status">{message}</p>
      {loadError && (
        <LoadFailed
          inline
          message={t('admin.keys.loadFailed', { reason: loadError })}
          onRetry={() => {
            setLoadError(null)
            void reload()
          }}
        />
      )}
      {!status && !loadError && !reauth && <Loading shape="rows" label={t('admin.keys.loading')} />}
      {section && (
        <>
          <Summary status={section.status} />
          {section.status.rotation === null && <KitCheck {...section} />}
          {section.status.keySource === 'environment' ? <ExternalRotation {...section} /> : <FileRotation {...section} />}
          <CopiedKey />
        </>
      )}
    </section>
  )
}

function Summary({ status }: { status: KeyStatus }) {
  const { t } = useTranslation()
  const keys = (found: ProcessKeys | null) => {
    if (!found) return t('admin.keys.notReported')
    const next = found.nextProblem ? t('admin.keys.nextDamaged') : found.nextKeyId && t('admin.keys.withNext', { id: found.nextKeyId })
    return [found.keyId ?? t('admin.keys.unreadable'), next].filter(Boolean).join(', ')
  }
  const external = status.externalKeys
  // The worker reports its keys only while a second one is offered.
  const rotating = external && (status.rotation !== null || external.api.nextKeyId || external.api.nextProblem || external.worker)
  const rows: [string, string][] = [
    [t('admin.keys.current'), status.masterKeyId ?? ''],
    [t('admin.keys.keptIn'), status.keySource === 'environment' ? t('admin.keys.inSecret') : (status.keyFile ?? '')],
    [t('admin.keys.confirmed'), status.kitConfirmedAt ? formatDate(status.kitConfirmedAt) : t('admin.keys.never')],
    ...(rotating
      ? ([
          [t('admin.keys.apiHas'), keys(external.api)],
          [t('admin.keys.workerHas'), keys(external.worker)],
        ] as [string, string][])
      : []),
  ]
  return (
    <Panel id="keys-summary" title={t('admin.keys.summary')}>
      <dl className="facts">
        {rows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <p className="field-hint">{t('admin.keys.idHint')}</p>
    </Panel>
  )
}

/** Two groups of the current kit, to be sure that the owner can still find it. */
function KitCheck({ status, reload, done, onReauth }: SectionProps) {
  const { t } = useTranslation()
  const [groups, setGroups] = useState<number[] | null>(null)
  const start = useAction()
  const ask = async () => setGroups((await fetchKitChallenge()).groups)
  const submit = (typed: [string, string]) =>
    passReauth(onReauth, async () => {
      await confirmKit(typed)
      setGroups(null)
      done(t('admin.keys.check.done'))
      await reload()
    })
  return (
    <Panel id="keys-check" title={t('admin.keys.check.title')}>
      <p className={status.kitReminderDue ? 'field-error' : 'panel-lead'}>{status.kitReminderDue ? t('admin.keys.check.due') : t('admin.keys.check.body')}</p>
      {start.reauth && <ReauthPrompt />}
      {start.error && <p className="field-error" role="alert">{start.error}</p>}
      {groups ? (
        <KitGroupsForm groups={groups} submit={submit} onMismatch={() => void ask().catch(() => {})} submitLabel={t('admin.keys.check.submit')} busyText={t('setup.confirm.submitting')} />
      ) : (
        <Button onClick={() => void start.run(ask)} busy={start.pending} busyText={t('setup.confirm.loading')}>
          {t('admin.keys.check.start')}
        </Button>
      )}
    </Panel>
  )
}

/** The forms list problems themselves; a session that is too old needs the prompt at the top. */
async function passReauth(onReauth: () => void, action: () => Promise<void>): Promise<void> {
  try {
    await action()
  } catch (error) {
    if (needsReauth(error)) onReauth()
    throw error
  }
}

function RotationIntro() {
  const { t } = useTranslation()
  return (
    <>
      <p className="panel-lead">{t('admin.keys.rotate.what')}</p>
      <ul className="auth-points">
        <li>{t('admin.keys.rotate.when')}</li>
        <li>{t('admin.keys.rotate.photos')}</li>
        <li>{t('admin.keys.rotate.oldKit')}</li>
      </ul>
    </>
  )
}

/** The master key is a file on the server: OpenPhotos makes the new key and shows its kit once. */
function FileRotation({ status, reload, done, onReauth }: SectionProps) {
  const { t } = useTranslation()
  const [kit, setKit] = useState<ShownKit | null>(null)
  const [sure, setSure] = useState(false)
  const [saved, setSaved] = useState(false)
  const act = useAction()

  const start = () =>
    act.run(async () => {
      const issued = await prepareRotation()
      if (issued.kit !== null) setKit({ ...issued, kit: issued.kit })
      setSure(false)
      await reload()
    }, 'start')
  const abandon = () =>
    act.run(async () => {
      await abandonRotation()
      setKit(null)
      setSaved(false)
      done(t('admin.keys.rotate.abandoned'))
      await reload()
    }, 'abandon')
  const submit = (typed: [string, string]) =>
    passReauth(onReauth, async () => {
      const after = await confirmRotation(typed)
      setKit(null)
      setSaved(false)
      done(after.rotation === null ? t('admin.keys.rotate.finished') : t('admin.keys.rotate.committed'))
      await reload()
    })
  const groups = status.challenge?.purpose === 'rotation' ? status.challenge.groups : kit?.challenge.groups
  // The kit in memory counts even if the status could not be loaded again after it was made.
  const idle = status.rotation === null && !kit
  const quit = (
    <Button onClick={() => void abandon()} {...act.button('abandon')}>
      {t('admin.keys.rotate.abandon')}
    </Button>
  )

  return (
    <Panel id="keys-rotate" title={t('admin.keys.rotate.title')}>
      <RotationIntro />
      {act.reauth && <ReauthPrompt />}
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      {idle && !sure && <Button onClick={() => setSure(true)}>{t('admin.keys.rotate.open')}</Button>}
      {idle && sure && (
        <div className="inline-alert">
          <p>{t('admin.keys.rotate.sure')}</p>
          <Button variant="primary" onClick={() => void start()} {...act.button('start')} busyText={t('setup.kit.creating')}>
            {t('admin.keys.rotate.create')}
          </Button>
          <Button onClick={() => setSure(false)} disabled={act.pending}>{t('action.cancel')}</Button>
        </div>
      )}
      {(kit || status.rotation === 'prepared') && (
        <>
          {kit ? (
            <>
              <h3>{t('setup.kit.showTitle')}</h3>
              <KitSheet kit={kit} />
              <CheckField id="kit-saved" label={t('setup.kit.saved')} checked={saved} onChange={(e) => setSaved(e.target.checked)} />
            </>
          ) : (
            <p className="auth-notice">{t('admin.keys.rotate.lostPage')}</p>
          )}
          {groups && (saved || !kit) ? (
            <KitGroupsForm groups={groups} submit={submit} onMismatch={() => void reload()} submitLabel={t('admin.keys.rotate.confirm')} busyText={t('admin.keys.rotate.confirming')}>
              {quit}
            </KitGroupsForm>
          ) : (
            <div className="auth-actions">{quit}</div>
          )}
        </>
      )}
      {status.rotation === 'committed' && <Finish status={status} reload={reload} done={done} onReauth={onReauth} note={t('admin.keys.rotate.bucketWait')} />}
      {status.rotation === null && status.previousKeyFilePresent && (
        <div className="inline-alert">
          <p>{t('admin.keys.rotate.previous', { path: `${status.keyFile ?? ''}.prev` })}</p>
          <Button
            onClick={() =>
              void act.run(async () => {
                await deletePreviousKey()
                done(t('admin.keys.rotate.previousDeleted'))
                await reload()
              }, 'previous')
            }
            {...act.button('previous')}
          >
            {t('admin.keys.rotate.deletePrevious')}
          </Button>
        </div>
      )}
    </Panel>
  )
}

/** Deletes what only the old kit opens. There is no way back after it, so it asks once more. */
function Finish({ reload, done, note, disabled }: SectionProps & { note: string; disabled?: boolean }) {
  const { t } = useTranslation()
  const [sure, setSure] = useState(false)
  const act = useAction()
  return (
    <>
      <p>{note}</p>
      <CheckField id="rotation-sure" label={t('admin.keys.rotate.finishSure')} checked={sure} onChange={(e) => setSure(e.target.checked)} />
      {act.reauth && <ReauthPrompt />}
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      <Button
        variant="primary"
        disabled={!sure || disabled}
        busy={act.pending}
        busyText={t('admin.keys.rotate.finishing')}
        onClick={() =>
          void act.run(async () => {
            await finishRotation()
            done(t('admin.keys.rotate.finished'))
            await reload()
          })
        }
      >
        {t('admin.keys.rotate.finish')}
      </Button>
    </>
  )
}

/** The master key is a secret of the platform (Cloudflare): the owner changes it, and this says what to do and when. */
function ExternalRotation({ status, reload, done, onReauth }: SectionProps) {
  const { t } = useTranslation()
  const act = useAction()
  const { step, workerWaits, sameKey } = externalStep(status)
  const next = status.externalKeys?.api.nextKeyId
  const groups = status.challenge?.purpose === 'rotation' ? status.challenge.groups : null
  const current = (n: number) => ({ 'aria-current': n === step ? ('step' as const) : undefined, className: n < step ? 'is-done' : undefined })
  const again = (
    <Button onClick={() => void act.run(reload, 'again')} {...act.button('again')}>
      {t('status.checkAgain')}
    </Button>
  )
  const submit = (typed: [string, string]) =>
    passReauth(onReauth, async () => {
      await confirmRotation(typed)
      done(t('admin.keys.rotate.committed'))
      await reload()
    })
  const abandon = () =>
    act.run(async () => {
      await abandonRotation()
      done(t('admin.keys.external.abandoned'))
      await reload()
    }, 'abandon')

  return (
    <Panel id="keys-rotate" title={t('admin.keys.rotate.title')}>
      <RotationIntro />
      <p>{t('admin.keys.external.lead')}</p>
      {act.reauth && <ReauthPrompt />}
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      <ol className="rotation-steps">
        <li {...current(1)}>
          <h3>{t('admin.keys.external.make')}</h3>
          <p>{t('admin.keys.external.makeBody')}</p>
          <p>
            <code>{KEYS_INIT}</code>
          </p>
        </li>
        <li {...current(2)}>
          <h3>{t('admin.keys.external.add')}</h3>
          <p>{t('admin.keys.external.addBody', { name: 'OPENPHOTOS_MASTER_KEY_NEXT' })}</p>
          <p>{t('admin.keys.external.restart')}</p>
          {status.externalKeys?.api.nextProblem && <p className="field-error">{t('error.code.next_key_damaged')}</p>}
          {sameKey && <p className="field-error">{t('error.code.next_key_same')}</p>}
          {step === 1 && again}
        </li>
        <li {...current(3)}>
          <h3>{t('admin.keys.external.confirm')}</h3>
          <p>{t('admin.keys.external.confirmBody')}</p>
          {step === 3 && (
            <>
              <p className="kit-meta">
                {t('admin.keys.external.newId')}: <code>{next ?? t('admin.keys.unreadable')}</code>
              </p>
              {workerWaits && <p className="auth-notice">{t('error.code.worker_key_old')}</p>}
              {status.rotation === null ? (
                <div className="auth-actions">
                  <Button
                    variant="primary"
                    onClick={() =>
                      void act.run(async () => {
                        await prepareRotation()
                        await reload()
                      }, 'start')
                    }
                    {...act.button('start')}
                  >
                    {t('admin.keys.external.sameId')}
                  </Button>
                  {workerWaits && again}
                </div>
              ) : (
                <>
                  {groups && (
                    <KitGroupsForm groups={groups} submit={submit} onMismatch={() => void reload()} submitLabel={t('admin.keys.rotate.confirm')} busyText={t('admin.keys.rotate.confirming')}>
                      <Button onClick={() => void abandon()} {...act.button('abandon')}>
                        {t('admin.keys.rotate.abandon')}
                      </Button>
                    </KitGroupsForm>
                  )}
                  {workerWaits && again}
                </>
              )}
            </>
          )}
        </li>
        <li {...current(4)}>
          <h3>{t('admin.keys.external.move')}</h3>
          <p>{t('admin.keys.external.moveBody', { main: 'OPENPHOTOS_MASTER_KEY', next: 'OPENPHOTOS_MASTER_KEY_NEXT' })}</p>
          <p>{t('admin.keys.external.bothWork')}</p>
          {step === 4 && again}
        </li>
        <li {...current(5)}>
          <h3>{t('admin.keys.external.end')}</h3>
          {step === 5 ? (
            <Finish status={status} reload={reload} done={done} onReauth={onReauth} note={t('admin.keys.external.endReady')} />
          ) : (
            <p>{t('admin.keys.external.endBody')}</p>
          )}
        </li>
      </ol>
    </Panel>
  )
}

/** What a rotation does and does not help against, said before the owner relies on it. */
function CopiedKey() {
  const { t } = useTranslation()
  return (
    <Panel id="keys-copied" title={t('admin.keys.copied.title')}>
      <p>{t('admin.keys.copied.both')}</p>
      <ol className="auth-points">
        <li>{t('admin.keys.copied.bucket')}</li>
        <li>{t('admin.keys.copied.rotate')}</li>
        <li>{t('admin.keys.copied.versions')}</li>
      </ol>
      <p>{t('admin.keys.copied.already')}</p>
      <p>{t('admin.keys.copied.system')}</p>
    </Panel>
  )
}
