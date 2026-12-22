/**
 * Passkeys on the account page: list, add, rename, remove (auth service `/api/auth/passkey/*`, auth/README.md).
 * Adding and removing need a session signed in within the last 12 hours; when the server says so
 * (403 `SESSION_NOT_FRESH`) the section offers to sign in again and returns to this page.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { authClient, callAuth } from '../../auth/client'
import { errorText } from '../../auth/errors'
import { useAction } from '../../auth/useAction'
import { Button } from '../../ui/Button'
import { Dialog } from '../../ui/Dialog'
import { TextField } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { Panel, ReauthPrompt } from './shared'
import { formatDate } from './format'

type PasskeyRow = { id: string; name?: string | null; deviceType?: string; backedUp?: boolean; createdAt?: string | Date | null }

const supported = () => typeof window !== 'undefined' && typeof window.PublicKeyCredential === 'function'

export function PasskeysSection() {
  const { t } = useTranslation()
  const [rows, setRows] = useState<PasskeyRow[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [renaming, setRenaming] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [removing, setRemoving] = useState<PasskeyRow | null>(null)
  const [status, setStatus] = useState('')
  const add = useAction()
  const rename = useAction()
  const remove = useAction()
  const addInput = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    try {
      setRows(await callAuth<PasskeyRow[]>((fetchOptions) => authClient.passkey.listUserPasskeys({ fetchOptions }) as never))
      setLoadError(null)
    } catch (error) {
      setLoadError(errorText(t, error))
    }
  }, [t])

  useEffect(() => {
    void load()
  }, [load])

  const onAdd = async () => {
    const ok = await add.run(async () => {
      await callAuth<unknown>((fetchOptions) => authClient.passkey.addPasskey({ name: name.trim() || undefined, fetchOptions }) as never)
    })
    if (ok) {
      setName('')
      setStatus(t('passkeys.added'))
      await load()
    }
  }

  const onRename = async (row: PasskeyRow) => {
    const next = renameValue.trim()
    if (!next) return
    const ok = await rename.run(async () => {
      await callAuth<unknown>((fetchOptions) => authClient.passkey.updatePasskey({ id: row.id, name: next, fetchOptions }) as never)
    })
    if (ok) {
      setRenaming(null)
      setStatus(t('passkeys.renamed'))
      await load()
    }
  }

  const onRemove = async () => {
    if (!removing) return
    const ok = await remove.run(async () => {
      await callAuth<unknown>((fetchOptions) => authClient.passkey.deletePasskey({ id: removing.id, fetchOptions }) as never)
    })
    // A refused removal (the session is too old) keeps the dialog's context; the prompt below offers a new sign-in.
    setRemoving(null)
    if (ok) {
      setStatus(t('passkeys.removed'))
      await load()
    }
  }

  return (
    <Panel id="account-passkeys" title={t('passkeys.title')}>
      <p className="panel-lead">{t('passkeys.lead')}</p>
      {loadError && (
        <LoadFailed
          inline
          message={t('passkeys.loadFailed', { reason: loadError })}
          onRetry={() => {
            setLoadError(null)
            void load()
          }}
        />
      )}
      {!rows && !loadError && <Loading shape="rows" count={1} label={t('passkeys.loading')} />}
      {rows && rows.length === 0 && <p>{t('passkeys.none')}</p>}
      {rows && rows.length > 0 && (
        <ul className="row-list">
          {rows.map((row) => (
            <li key={row.id}>
              {renaming === row.id ? (
                <form
                  className="row-form"
                  onSubmit={(event) => {
                    event.preventDefault()
                    void onRename(row)
                  }}
                >
                  <TextField id={`passkey-name-${row.id}`} label={t('passkeys.nameLabel')} value={renameValue} maxLength={64} onChange={(e) => setRenameValue(e.target.value)} autoComplete="off" />
                  <div className="row-actions">
                    <Button type="submit" variant="primary" busy={rename.pending} busyText={t('busy.saving')} disabled={!renameValue.trim()}>
                      {t('action.save')}
                    </Button>
                    <Button onClick={() => setRenaming(null)}>{t('action.cancel')}</Button>
                  </div>
                </form>
              ) : (
                <>
                  <div className="row-main">
                    <strong>{row.name || t('passkeys.unnamed')}</strong>
                    <span className="row-sub">
                      {t('passkeys.created', { date: formatDate(row.createdAt) })}
                      {row.backedUp ? ` · ${t('passkeys.synced')}` : ''}
                    </span>
                  </div>
                  <div className="row-actions">
                    <Button
                      aria-label={t('passkeys.renameNamed', { name: row.name || t('passkeys.unnamed') })}
                      onClick={() => {
                        setRenaming(row.id)
                        setRenameValue(row.name ?? '')
                      }}
                    >
                      {t('passkeys.rename')}
                    </Button>
                    <Button variant="danger" aria-label={t('passkeys.removeNamed', { name: row.name || t('passkeys.unnamed') })} onClick={() => setRemoving(row)}>
                      {t('passkeys.remove')}
                    </Button>
                  </div>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {rename.error && <p className="field-error" role="alert">{rename.error}</p>}
      {remove.error && <p className="field-error" role="alert">{remove.error}</p>}
      {(add.reauth || remove.reauth || rename.reauth) && <ReauthPrompt />}

      {supported() ? (
        <form
          className="row-form row-form--add"
          onSubmit={(event) => {
            event.preventDefault()
            void onAdd()
          }}
        >
          <TextField ref={addInput} id="passkey-new-name" label={t('passkeys.newName')} hint={t('passkeys.newNameHint')} value={name} maxLength={64} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          <Button type="submit" variant="primary" busy={add.pending} busyText={t('passkeys.adding')}>
            {t('passkeys.add')}
          </Button>
        </form>
      ) : (
        <p className="auth-notice">{t('passkeys.unsupported')}</p>
      )}
      {add.error && <p className="field-error" role="alert">{add.error}</p>}
      <p role="status" className="sr-only">
        {status}
      </p>

      <Dialog open={removing !== null} onClose={() => setRemoving(null)} labelledBy="remove-passkey-title">
        <h2 id="remove-passkey-title">{t('passkeys.removeTitle')}</h2>
        <p>{t('passkeys.removeBody', { name: removing?.name || t('passkeys.unnamed') })}</p>
        <div className="row-actions">
          <Button onClick={() => setRemoving(null)}>{t('action.cancel')}</Button>
          <Button variant="danger" onClick={() => void onRemove()} busy={remove.pending} busyText={t('busy.removing')}>
            {t('passkeys.remove')}
          </Button>
        </div>
      </Dialog>
    </Panel>
  )
}
