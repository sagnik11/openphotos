import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { createInvite, createResetLink, listInvites, revokeInvite, ROLES, type CreatedLink, type PendingLink, type Role } from '../../auth/api'
import { authClient, callAuth } from '../../auth/client'
import { errorText, needsReauth } from '../../auth/errors'
import { useUser } from '../../auth/session'
import { useAction } from '../../auth/useAction'
import { changeAccess, fetchSharedAdmin, fetchSharedLibrary, type LibraryAccess, type SharedLibrary, type SharedLibraryAdmin } from '../../sharing/library'
import { Button } from '../../ui/Button'
import { SelectField } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { CopyLink, Panel, ReauthPrompt } from '../account/shared'
import { formatDate } from '../account/format'
import { MailPanel } from './MailPanel'
import { SharedLibraryPanel } from './SharedLibraryPanel'
import { useAccessOptions } from './useAccessOptions'

type UserRow = { id: string; name: string; email: string; role?: string | null; banned?: boolean | null }

const asRole = (value: string | null | undefined): Role => (ROLES.includes(value as Role) ? (value as Role) : 'member')

/**
 * Users of the server: invite with a role, copy the link, change roles, disable and enable (owners). The owner also
 * decides here whether everyone sees everyone's photos, and who does (`SharedLibraryPanel`).
 */
export function UsersPage() {
  const { t } = useTranslation()
  const me = useUser()
  const isOwner = me.role === 'owner'
  const [users, setUsers] = useState<UserRow[] | null>(null)
  const [pending, setPending] = useState<PendingLink[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reauth, setReauth] = useState(false)
  const [role, setRole] = useState<Role>('member')
  const [created, setCreated] = useState<{ link: CreatedLink; label: string } | null>(null)
  const [status, setStatus] = useState('')
  const [library, setLibrary] = useState<Pick<SharedLibrary, 'on' | 'locations'> | null>(null)
  const [shared, setShared] = useState<SharedLibraryAdmin | null>(null)
  const accessOptions = useAccessOptions()
  const invite = useAction()
  const act = useAction()

  const load = useCallback(async () => {
    try {
      const [list, links] = await Promise.all([
        callAuth<{ users: UserRow[] }>((fetchOptions) => authClient.admin.listUsers({ query: { limit: 200 }, fetchOptions }) as never),
        listInvites(),
      ])
      setUsers(list.users)
      setPending(links.filter((link) => link.purpose === 'invite'))
      setLoadError(null)
      setReauth(false)
    } catch (error) {
      if (needsReauth(error)) setReauth(true)
      else setLoadError(errorText(t, error))
    }
  }, [t])

  useEffect(() => {
    void load()
  }, [load])

  // Apart from the list: a server that is still starting without it shows the page as before.
  const loadShared = useCallback(async () => {
    try {
      if (!isOwner) return setLibrary(await fetchSharedLibrary())
      const next = await fetchSharedAdmin()
      setShared(next)
      setLibrary(next)
    } catch (error) {
      if (needsReauth(error)) setReauth(true)
    }
  }, [isOwner])
  useEffect(() => {
    void loadShared()
  }, [loadShared])
  const onShared = useCallback((next: SharedLibraryAdmin) => {
    setShared(next)
    setLibrary(next)
  }, [])

  const onReauth = useCallback(() => setReauth(true), [])

  const onInvite = async () => {
    let link: CreatedLink | null = null
    const ok = await invite.run(async () => {
      link = await createInvite(isOwner ? role : 'member')
    })
    if (ok && link) {
      setCreated({ link, label: t('admin.users.inviteLink', { role: t(`role.${(link as CreatedLink).role}`) }) })
      await load()
    }
  }

  const change = async (key: string, message: string, action: () => Promise<unknown>) => {
    if (await act.run(async () => void (await action()), key)) {
      setStatus(message)
      await Promise.all([load(), loadShared()])
    }
  }

  const resetLink = async (user: UserRow) => {
    let link: CreatedLink | null = null
    if (await act.run(async () => void (link = await createResetLink(user.id)), `reset-${user.id}`)) {
      setCreated({ link: link!, label: t('admin.users.resetLink', { name: user.name }) })
    }
  }

  const roleOptions = (isOwner ? ROLES : (['member'] as Role[])).map((r) => ({ value: r, label: t(`role.${r}`) }))

  return (
    <section className="content settings-page">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('admin.eyebrow')}</p>
          <h1>{t('admin.users.title')}</h1>
        </div>
      </div>
      {(reauth || invite.reauth || act.reauth) && <ReauthPrompt />}
      {loadError && (
        <LoadFailed
          inline
          message={t('admin.users.loadFailed', { reason: loadError })}
          onRetry={() => {
            setLoadError(null)
            void load()
          }}
        />
      )}

      <Panel id="admin-invite" title={t('admin.users.inviteTitle')}>
        <p className="panel-lead">{t('admin.users.inviteLead')}</p>
        {library?.on && (
          <p className="field-hint">
            {library.locations ? t('admin.shared.inviteLocated') : t('admin.shared.invite')} {isOwner ? t('admin.shared.inviteExisting') : t('admin.shared.inviteExistingAdmin')}
          </p>
        )}
        <div className="row-form row-form--add">
          {isOwner ? (
            <SelectField id="invite-role" label={t('admin.users.inviteRole')} value={role} onChange={(v) => setRole(v as Role)} options={roleOptions} />
          ) : (
            <p className="field-hint">{t('admin.users.membersOnly')}</p>
          )}
          <Button variant="primary" onClick={() => void onInvite()} busy={invite.pending} busyText={t('busy.creating')}>
            {t('admin.users.createInvite')}
          </Button>
        </div>
        {invite.error && <p className="field-error" role="alert">{invite.error}</p>}
        {created && (
          <div className="created-link">
            <CopyLink link={created.link.link} label={created.label} />
            <p className="field-hint">{t('admin.users.linkOnce', { date: formatDate(created.link.expiresAt) })}</p>
          </div>
        )}
        {pending.length > 0 && (
          <>
            <h3>{t('admin.users.pending')}</h3>
            <ul className="row-list">
              {pending.map((link) => (
                <li key={link.id}>
                  <div className="row-main">
                    <strong>{t(`role.${link.role}`)}</strong>
                    <span className="row-sub">{t('admin.users.expires', { date: formatDate(link.expiresAt) })}</span>
                  </div>
                  <Button aria-label={t('admin.users.revokeNamed', { role: t(`role.${link.role}`) })} onClick={() => void change(link.id, t('admin.users.revoked'), () => revokeInvite(link.id))} {...act.button(link.id)}>
                    {t('admin.users.revoke')}
                  </Button>
                </li>
              ))}
            </ul>
          </>
        )}
      </Panel>

      {isOwner && shared && !reauth && <SharedLibraryPanel shared={shared} onChanged={onShared} />}

      <Panel id="admin-users" title={t('admin.users.listTitle')}>
        {act.error && <p className="field-error" role="alert">{act.error}</p>}
        {!users && !loadError && !reauth && <Loading shape="rows" label={t('admin.users.loading')} />}
        {users && (
          <ul className="row-list user-list">
            {users.map((user) => {
              const self = user.id === me.id
              const disabled = user.banned === true
              const access = shared?.on ? shared.members.find((m) => m.id === user.id) : undefined
              return (
                <li key={user.id}>
                  <div className="row-main">
                    <strong>
                      {user.name} {self && <span className="badge">{t('admin.users.you')}</span>}
                    </strong>
                    <span className="row-sub">{user.email}</span>
                    {disabled && <span className="badge badge--warn">{t('admin.users.disabled')}</span>}
                  </div>
                  {isOwner ? (
                    <div className="row-actions">
                      <SelectField
                        id={`role-${user.id}`}
                        label={t('admin.users.roleOf', { name: user.name })}
                        value={asRole(user.role)}
                        onChange={(next) => void change(`role-${user.id}`, t('admin.users.roleChanged', { name: user.name }), () => callAuth<unknown>((fetchOptions) => authClient.admin.setRole({ userId: user.id, role: next as never, fetchOptions }) as never))}
                        options={roleOptions}
                        hint={self ? t('admin.users.selfRole') : undefined}
                        disabled={self || act.pending}
                      />
                      {access && !access.fixed && (
                        <SelectField
                          id={`access-${user.id}`}
                          label={t('admin.shared.accessOf', { name: user.name })}
                          value={access.access}
                          onChange={(next) =>
                            void change(`access-${user.id}`, t('admin.shared.accessChanged', { name: user.name }), () => changeAccess(user.id, next as LibraryAccess))
                          }
                          options={accessOptions}
                          hint={access.access === 'all' ? t('admin.shared.accessHint.all') : t('admin.shared.accessHint.albums')}
                          disabled={act.pending}
                        />
                      )}
                      {!self && (
                        <>
                          <Button
                            aria-label={disabled ? t('admin.users.enableNamed', { name: user.name }) : t('admin.users.disableNamed', { name: user.name })}
                            onClick={() =>
                              void change(`ban-${user.id}`, disabled ? t('admin.users.enabled', { name: user.name }) : t('admin.users.disabledDone', { name: user.name }), () =>
                                callAuth<unknown>((fetchOptions) =>
                                  (disabled ? authClient.admin.unbanUser({ userId: user.id, fetchOptions }) : authClient.admin.banUser({ userId: user.id, fetchOptions })) as never,
                                ),
                              )
                            }
                            {...act.button(`ban-${user.id}`)}
                          >
                            {disabled ? t('admin.users.enable') : t('admin.users.disable')}
                          </Button>
                          {!disabled && (
                            <Button aria-label={t('admin.users.resetNamed', { name: user.name })} onClick={() => void resetLink(user)} {...act.button(`reset-${user.id}`)}>
                              {t('admin.users.reset')}
                            </Button>
                          )}
                        </>
                      )}
                    </div>
                  ) : (
                    <span className="badge">{t(`role.${asRole(user.role)}`)}</span>
                  )}
                </li>
              )
            })}
          </ul>
        )}
        <p role="status" className="sr-only">
          {status}
        </p>
      </Panel>

      {isOwner && !reauth && <MailPanel onReauth={onReauth} />}
    </section>
  )
}
