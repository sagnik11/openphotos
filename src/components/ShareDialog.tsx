import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import { isApiError } from '../api/http'
import { errorText, needsReauth } from '../auth/errors'
import { useAuth } from '../auth/session'
import { formatDate } from '../i18n/format'
import { CopyLink } from '../pages/account/shared'
import {
  initialsOf,
  isEmail,
  savePendingShare,
  sharingApi,
  type AlbumLocation,
  type LocationSettings,
  type PendingShare,
  type Share,
  type ShareResult,
  type ShareRole,
  type SharingApi,
} from '../sharing/api'
import type { AlbumSummary } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'
import { Loading, LoadFailed } from '../ui/Loading'
import { useSharedLibrary } from '../sharing/library'
import { LocationChoice } from './LocationChoice'

const ROLES: ShareRole[] = ['viewer', 'contributor']
const NO_LOCATION: LocationSettings = { includeLocation: false, sendUncleaned: false }

/** A fresh sign-up link for one person, shown under them: from creating the share or from "Copy link again". */
type Link = { url: string; expiresAt: string | null; emailSent: boolean; renewed: boolean }

type Props = {
  album: AlbumSummary
  onClose: () => void
  /** The people list changed here (avatars follow at once). */
  onChange?: (shares: Share[]) => void
  /** A share to send again at once: the user came back from signing in again (`reauth_required`). */
  retry?: PendingShare | null
  /** Bumped by live updates when the shares changed elsewhere: the list fetches again. */
  revision?: number
  api?: SharingApi
}

const whoOf = (share: Share) => share.name ?? share.email

const dateOf = (iso: string | null) => (iso ? formatDate(new Date(iso)) : null)

/** What an error means for the email field, if it is about the email; null for anything else. */
function emailProblem(t: TFunction, error: unknown): string | null {
  if (!isApiError(error)) return null
  if (error.status === 422) return t('share.emailInvalid')
  if (error.code === 'cannot_share_with_self' || error.code === 'invite_required') return errorText(t, error)
  return null
}

/** Error text for a share request (the album went away, the user lost ownership, too fast, offline). */
function shareErrorText(t: TFunction, error: unknown): string {
  if (isApiError(error) && error.status === 404) return t('share.albumGone')
  return errorText(t, error)
}

/**
 * Sharing an album by email (SHR-5), for its owner: an email and a role, then the people it is shared with, each with
 * their role, a pending badge and the invite's expiry for people without an account yet, and Remove (which asks
 * first). A share with someone new answers with a sign-up link to copy; the server shows it only once, so "Copy link
 * again" shares again, which makes a new link and retires the old one. Creating an invite needs a recent sign-in:
 * on `reauth_required` the dialog offers to sign in again, remembers the share, and retries it when the user is back.
 *
 * "Include location" (OP-063) is off for everyone until the owner switches it on, for a new share or for a person in
 * the list. The dialog says what people get, and how many files cannot be sent without their location.
 */
export function ShareDialog({ album, onClose, onChange, retry = null, revision = 0, api = sharingApi }: Props) {
  const { t } = useTranslation()
  const { requireReauth } = useAuth()
  const titleId = useId()
  const peopleId = useId()
  const emailRef = useRef<HTMLInputElement>(null)
  const [email, setEmail] = useState(retry?.email ?? '')
  const [role, setRole] = useState<ShareRole>(retry?.role ?? 'viewer')
  const [location, setLocation] = useState<LocationSettings>(retry?.location ?? NO_LOCATION)
  const [files, setFiles] = useState<AlbumLocation | null>(null)
  const [emailError, setEmailError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<ShareResult | null>(null)
  const [reauth, setReauth] = useState<PendingShare | null>(null)
  const [shares, setShares] = useState<Share[] | null>(null)
  const [listError, setListError] = useState(false)
  const [links, setLinks] = useState<Record<string, Link>>({})
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null)
  const [rowBusy, setRowBusy] = useState<string | null>(null)
  const [status, setStatus] = useState('')
  const [removing, setRemoving] = useState<Share | null>(null)
  const mounted = useRef(true)
  const onChangeRef = useRef(onChange)
  useEffect(() => {
    onChangeRef.current = onChange
  })
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const update = useCallback((next: Share[]) => {
    setShares(next)
    onChangeRef.current?.(next)
  }, [])

  const load = useCallback(async () => {
    try {
      const list = await api.list(album.id)
      if (!mounted.current) return
      setListError(false)
      update(list)
    } catch {
      if (mounted.current) setListError(true)
    }
  }, [api, album.id, update])

  useEffect(() => {
    void load()
  }, [load, revision])

  // How many files cannot be sent without their location. Without the answer (an older server) nothing is said.
  useEffect(() => {
    api.ownLocation(album.id).then(
      (found) => mounted.current && setFiles(found),
      () => {},
    )
  }, [api, album.id, revision])

  /** Sends a share. `again` is "Copy link again" for a pending person: the answer's link goes under them. */
  const send = useCallback(
    async (target: { email: string; role: ShareRole; location?: LocationSettings }, again?: Share) => {
      if (again) {
        setRowBusy(again.id)
        setRowError(null)
      } else {
        setBusy(true)
        setFormError(null)
        setResult(null)
      }
      setReauth(null)
      try {
        const answer = await api.share(album.id, target.email, target.role, target.location)
        if (!mounted.current) return
        if (answer.inviteUrl) {
          setLinks((all) => ({
            ...all,
            [answer.share.id]: { url: answer.inviteUrl!, expiresAt: answer.inviteExpiresAt, emailSent: answer.emailSent, renewed: !!again },
          }))
        }
        if (!again) {
          setResult(answer)
          setEmail('')
          setLocation(NO_LOCATION)
          setStatus(answer.status === 'shared' ? t('share.shared', { who: whoOf(answer.share) }) : t('share.invited', { email: answer.share.email }))
        } else {
          // The new link shows under the person, with a note that the old one stopped working.
          setResult((shown) => (shown?.share.id === answer.share.id ? null : shown))
          setStatus(t('share.newLinkReady', { email: answer.share.email }))
        }
        void load()
      } catch (error) {
        if (!mounted.current) return
        if (needsReauth(error)) {
          setReauth({ albumId: album.id, ...target })
        } else if (again) {
          setRowError({ id: again.id, message: shareErrorText(t, error) })
        } else {
          const field = emailProblem(t, error)
          if (field) {
            setEmailError(field)
            emailRef.current?.focus()
          } else setFormError(shareErrorText(t, error))
        }
      } finally {
        if (mounted.current) {
          setBusy(false)
          setRowBusy(null)
        }
      }
    },
    [api, album.id, load, t],
  )

  // Back from signing in again: send the share that needed it.
  const retried = useRef(false)
  useEffect(() => {
    if (!retry || retried.current) return
    retried.current = true
    void send({ email: retry.email, role: retry.role, location: retry.location })
  }, [retry, send])

  function submit(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    const value = email.trim()
    if (!value) return setEmailError(t('share.emailRequired'))
    if (!isEmail(value)) return setEmailError(t('share.emailInvalid'))
    void send({ email: value, role, location })
  }

  async function change(share: Share, next: Partial<LocationSettings & { role: ShareRole }>, done: string) {
    setRowBusy(share.id)
    setRowError(null)
    try {
      const changed = await api.update(album.id, share.id, next)
      if (!mounted.current) return
      update((shares ?? []).map((s) => (s.id === share.id ? changed : s)))
      setStatus(done)
    } catch (error) {
      if (mounted.current) setRowError({ id: share.id, message: shareErrorText(t, error) })
    } finally {
      if (mounted.current) setRowBusy(null)
    }
  }

  async function revoke(share: Share) {
    setRowBusy(share.id)
    setRowError(null)
    try {
      await api.revoke(album.id, share.id)
      if (!mounted.current) return
      update((shares ?? []).filter((s) => s.id !== share.id))
      setLinks(({ [share.id]: _gone, ...rest }) => rest)
      if (result?.share.id === share.id) setResult(null)
      setStatus(t('share.removed', { who: whoOf(share) }))
      // The row and its buttons are gone: put focus somewhere useful in the dialog.
      emailRef.current?.focus()
    } catch (error) {
      if (mounted.current) setRowError({ id: share.id, message: shareErrorText(t, error) })
    } finally {
      if (mounted.current) setRowBusy(null)
    }
  }

  function signInAgain() {
    if (!reauth) return
    savePendingShare(reauth)
    requireReauth()
  }

  const library = useSharedLibrary()
  const resultLink = result?.status === 'invited' ? links[result.share.id] : undefined

  return (
    <>
      <Dialog open onClose={onClose} labelledBy={titleId} className="share-dialog">
        <h2 id={titleId}>{t('share.title', { name: album.name })}</h2>
        <p className="share-dialog__lead">{t('share.lead')}</p>
        <form onSubmit={submit} noValidate className="share-form">
          <TextField
            ref={emailRef}
            label={t('share.email')}
            type="email"
            inputMode="email"
            autoComplete="email"
            value={email}
            error={emailError}
            readOnly={busy}
            onChange={(e) => {
              setEmail(e.target.value)
              setEmailError(undefined)
            }}
          />
          <fieldset className="share-roles" disabled={busy}>
            <legend>{t('share.role')}</legend>
            {ROLES.map((value) => (
              <label key={value} className="share-role">
                <input
                  type="radio"
                  name={`${titleId}-role`}
                  value={value}
                  checked={role === value}
                  onChange={() => setRole(value)}
                  aria-labelledby={`${titleId}-${value}-name`}
                  aria-describedby={`${titleId}-${value}-hint`}
                />
                <b id={`${titleId}-${value}-name`}>{t(`share.roles.${value}`)}</b>
                <span id={`${titleId}-${value}-hint`}>{t(`share.roleHints.${value}`)}</span>
              </label>
            ))}
          </fieldset>
          <LocationChoice
            value={location}
            onChange={(next) => setLocation((now) => ({ ...now, ...next }))}
            files={files}
            explain="person"
            disabled={busy}
          />
          {library?.on && library.locations && <p className="field-hint">{t('share.location.library')}</p>}
          <Button type="submit" variant="primary" busy={busy} busyText={t('share.submitting')}>
            {t('share.submit')}
          </Button>
        </form>

        {reauth && (
          <div className="inline-alert" role="alert">
            <p>{t('share.reauthBody')}</p>
            <Button variant="primary" onClick={signInAgain}>
              {t('reauth.action')}
            </Button>
          </div>
        )}
        {formError && (
          <p className="share-dialog__error" role="alert">
            {formError}
          </p>
        )}

        {result?.status === 'shared' && <p className="share-result">{t('share.shared', { who: whoOf(result.share) })}</p>}
        {result?.status === 'invited' && resultLink && (
          <div className="share-result share-result--invite">
            <p>
              <b>{t('share.invited', { email: result.share.email })}</b>{' '}
              {resultLink.expiresAt ? t('share.inviteBody', { date: dateOf(resultLink.expiresAt) }) : t('share.inviteBodyNoDate')}
            </p>
            <CopyLink link={resultLink.url} label={t('share.inviteLink', { email: result.share.email })} />
            <p className="share-result__mail">{resultLink.emailSent ? t('share.emailSent') : t('share.sendYourself')}</p>
          </div>
        )}

        <section className="share-people" aria-labelledby={peopleId}>
          <h3 id={peopleId}>{t('share.people')}</h3>
          {listError && (
            <LoadFailed
              inline
              message={t('share.loadFailed')}
              onRetry={() => {
                setListError(false)
                void load()
              }}
            />
          )}
          {shares === null && !listError && <Loading shape="rows" count={1} label={t('share.loading')} />}
          {shares !== null && shares.length === 0 && <p className="share-people__empty">{t('share.nobody')}</p>}
          {shares !== null && shares.length > 0 && (
            <ul className="share-people__list">
              {shares.map((share) => {
                const who = whoOf(share)
                const link = links[share.id]
                const expires = share.status === 'pending' ? share.inviteExpiresAt : null
                const showLink = link && !(result?.status === 'invited' && result.share.id === share.id)
                return (
                  <li key={share.id} className="share-person">
                    <span className={share.status === 'pending' ? 'avatar avatar--pending' : 'avatar'} aria-hidden="true">
                      {initialsOf(share.name, share.email)}
                    </span>
                    <div className="share-person__who">
                      <b>{who}</b>
                      {share.name && <span>{share.email}</span>}
                      {share.status === 'pending' && (
                        <span className="share-person__pending">
                          <span className="badge">{t('share.pending')}</span>{' '}
                          {expires ? t('share.expires', { date: dateOf(expires) }) : t('share.expired')}
                        </span>
                      )}
                    </div>
                    <div className="share-person__actions">
                      <select
                        className="input"
                        aria-label={t('share.accessFor', { who })}
                        value={share.role}
                        disabled={rowBusy === share.id}
                        onChange={(e) => {
                          const next = e.target.value as ShareRole
                          void change(share, { role: next }, t('share.roleChanged', { who, role: t(`share.roles.${next}`) }))
                        }}
                      >
                        {ROLES.map((value) => (
                          <option key={value} value={value}>
                            {t(`share.roles.${value}`)}
                          </option>
                        ))}
                      </select>
                      {share.status === 'pending' && (
                        <Button
                          variant="ghost"
                          busy={rowBusy === share.id}
                          aria-label={t('share.copyAgainLabel', { who })}
                          onClick={() => void send({ email: share.email, role: share.role }, share)}
                        >
                          {t('share.copyAgain')}
                        </Button>
                      )}
                      <Button variant="ghost" aria-label={t('share.removeLabel', { who })} disabled={rowBusy === share.id} onClick={() => setRemoving(share)}>
                        {t('share.remove')}
                      </Button>
                    </div>
                    <LocationChoice
                      value={{ includeLocation: share.includeLocation ?? false, sendUncleaned: share.sendUncleaned ?? false }}
                      onChange={(next) => void change(share, next, t('share.location.changed', { who }))}
                      files={files}
                      who={who}
                      disabled={rowBusy === share.id}
                    />
                    {rowError?.id === share.id && (
                      <p className="share-dialog__error share-person__error" role="alert">
                        {rowError.message}
                      </p>
                    )}
                    {showLink && (
                      <div className="share-person__link">
                        <CopyLink link={link.url} label={t('share.inviteLink', { email: share.email })} />
                        <p className="share-result__mail">
                          {link.renewed ? `${t('share.newLinkNote')} ` : ''}
                          {link.expiresAt ? t('share.expires', { date: dateOf(link.expiresAt) }) : ''}
                        </p>
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </section>
        <p className="sr-only" role="status">
          {status}
        </p>
        <div className="dialog-actions">
          <Button onClick={onClose}>
            {t('share.done')}
          </Button>
        </div>
      </Dialog>
      {removing && (
        <Dialog open onClose={() => setRemoving(null)} labelledBy="share-remove-title" className="album-dialog">
          <h2 id="share-remove-title">{t('share.removeTitle', { who: whoOf(removing) })}</h2>
          <p>{t('share.removeBody')}</p>
          <div className="dialog-actions">
            <Button variant="ghost" onClick={() => setRemoving(null)}>
              {t('action.cancel')}
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                const share = removing
                setRemoving(null)
                void revoke(share)
              }}
            >
              {t('share.removeConfirm')}
            </Button>
          </div>
        </Dialog>
      )}
    </>
  )
}
