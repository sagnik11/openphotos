import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { fetchMailStatus, fetchMailTest, sendTestMail, type MailStatus, type MailTest } from '../../auth/api'
import { errorText, needsReauth } from '../../auth/errors'
import { useAction } from '../../auth/useAction'
import { Button } from '../../ui/Button'
import { Loading, LoadFailed } from '../../ui/Loading'
import { Panel } from '../account/shared'
import { MAIL_DOCS } from '../auth/mailDocs'

const ASK_EVERY_MS = 2000

/**
 * For the owner: whether the server sends mail, and a test mail to themselves. "Forgot password?" tells nobody when a
 * mail could not be sent, so this is where it shows. `onReauth`: the server wants a fresher session; the page asks
 * for it once for all its panels.
 */
export function MailPanel({ onReauth }: { onReauth: () => void }) {
  const { t } = useTranslation()
  const [status, setStatus] = useState<MailStatus | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [test, setTest] = useState<MailTest | null>(null)
  const send = useAction()

  const load = useCallback(() => {
    setFailed(null)
    fetchMailStatus().then(setStatus, (error: unknown) => (needsReauth(error) ? onReauth() : setFailed(errorText(t, error))))
  }, [t, onReauth])
  useEffect(load, [load])

  const waiting = test?.status === 'waiting' || test?.status === 'sending'
  const id = waiting ? test.id : null
  useEffect(() => {
    if (!id) return
    let live = true
    const timer = setInterval(() => {
      // An answer that does not come is asked for again.
      fetchMailTest(id).then(
        (next) => live && setTest(next),
        (error: unknown) => {
          if (!live || !needsReauth(error)) return
          setTest(null)
          onReauth()
        },
      )
    }, ASK_EVERY_MS)
    return () => {
      live = false
      clearInterval(timer)
    }
  }, [id, onReauth])

  const onTest = () => {
    setTest(null)
    void send.run(async () => {
      try {
        setTest(await sendTestMail())
      } catch (error) {
        if (!needsReauth(error)) throw error
        onReauth()
      }
    })
  }

  const outcome = () => {
    if (!test || !status) return ''
    if (test.status === 'waiting') return t('admin.mail.waiting')
    if (test.status === 'sending') return t('admin.mail.sending')
    if (test.status === 'sent') return t('admin.mail.sent', { email: status.testTo })
    const reason = t(`admin.mail.reason.${test.reason ?? 'failed'}`)
    return test.code ? `${t('admin.mail.failed', { reason })} ${t('admin.mail.code', { code: String(test.code) })}` : t('admin.mail.failed', { reason })
  }

  return (
    <Panel id="admin-mail" title={t('admin.mail.title')}>
      {failed && <LoadFailed inline message={failed} onRetry={load} />}
      {!status && !failed && <Loading shape="rows" label={t('admin.mail.loading')} />}
      {status && !status.configured && (
        <>
          <p className="panel-lead">{t('admin.mail.off')}</p>
          <p className="auth-foot">
            <a className="auth-link" href={MAIL_DOCS} target="_blank" rel="noreferrer">
              {t('forgot.offDocs')}
            </a>
          </p>
        </>
      )}
      {status?.configured && (
        <>
          <p className="panel-lead">{t('admin.mail.on')}</p>
          <dl className="facts">
            <div>
              <dt>{t('admin.mail.server')}</dt>
              <dd>
                {status.host}:{status.port}
              </dd>
            </div>
            <div>
              <dt>{t('admin.mail.sender')}</dt>
              <dd>{status.sender}</dd>
            </div>
          </dl>
          <p className="field-hint">{t('admin.mail.testHint', { email: status.testTo })}</p>
          <Button onClick={onTest} busy={send.pending || waiting} busyText={t('admin.mail.testing')}>
            {t('admin.mail.test')}
          </Button>
          {send.error && (
            <p className="field-error" role="alert">
              {send.error}
            </p>
          )}
          <p className="panel-status" role="status">
            {outcome()}
          </p>
        </>
      )}
    </Panel>
  )
}
