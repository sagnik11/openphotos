import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useAction } from '../../auth/useAction'
import { changeSharedLibrary, type LibraryAccess, type SharedLibraryAdmin, type SharedLibraryChange } from '../../sharing/library'
import { Button } from '../../ui/Button'
import { Dialog } from '../../ui/Dialog'
import { CheckField, SelectField } from '../../ui/Form'
import { Toggle } from '../../ui/Toggle'
import { Panel, ReauthPrompt } from '../account/shared'
import { useAccessOptions } from './useAccessOptions'

/** For the owner: whether everyone who was invited to the server sees everyone's photos. */
export function SharedLibraryPanel({ shared, onChanged }: { shared: SharedLibraryAdmin; onChanged: (next: SharedLibraryAdmin) => void }) {
  const { t } = useTranslation()
  const act = useAction()
  const [asking, setAsking] = useState(false)
  const [status, setStatus] = useState('')

  const change = async (body: SharedLibraryChange, said: string, key: string) => {
    const done = await act.run(async () => onChanged(await changeSharedLibrary(body)), key)
    if (done) setStatus(said)
    return done
  }

  return (
    <Panel id="admin-shared" title={t('admin.shared.title')}>
      <p className="panel-lead">{shared.on ? t('admin.shared.on') : t('admin.shared.off')}</p>
      {shared.on && (
        <>
          <Toggle
            checked={shared.locations}
            disabled={act.pending}
            label={t('admin.shared.locations')}
            onChange={(locations) => void change({ locations }, locations ? t('admin.shared.locationsOn') : t('admin.shared.locationsOff'), 'locations')}
          />
          <p className="field-hint">{t('admin.shared.locationsHint')}</p>
        </>
      )}
      {act.reauth && !asking && <ReauthPrompt />}
      {act.error && !asking && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <div className="panel-actions">
        {shared.on ? (
          <Button onClick={() => void change({ on: false }, t('admin.shared.stopped'), 'stop')} {...act.button('stop')}>
            {t('admin.shared.stop')}
          </Button>
        ) : (
          <Button
            onClick={() => {
              act.clear()
              setAsking(true)
            }}
          >
            {t('admin.shared.start')}
          </Button>
        )}
      </div>
      <p role="status" className="panel-status">
        {status}
      </p>
      {asking && (
        <StartDialog
          shared={shared}
          act={act}
          onClose={() => setAsking(false)}
          onStart={async (body) => {
            if (await change({ ...body, on: true }, t('admin.shared.started'), 'start')) setAsking(false)
          }}
        />
      )}
    </Panel>
  )
}

/** Says what it means, and asks about each member: nobody sees more than the owner said here. */
function StartDialog({
  shared,
  act,
  onStart,
  onClose,
}: {
  shared: SharedLibraryAdmin
  act: ReturnType<typeof useAction>
  onStart: (body: SharedLibraryChange) => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const options = useAccessOptions()
  const [locations, setLocations] = useState(false)
  const members = shared.members.filter((m) => !m.fixed)
  const [chosen, setChosen] = useState<Record<string, LibraryAccess>>(() => Object.fromEntries(members.map((m) => [m.id, m.access])))
  return (
    <Dialog open onClose={onClose} labelledBy="shared-start-title" className="album-dialog">
      <h2 id="shared-start-title">{t('admin.shared.ask.title')}</h2>
      <p>{t('admin.shared.ask.body')}</p>
      <p>{t('admin.shared.ask.not')}</p>
      {members.length > 0 && (
        <>
          <h3>{t('admin.shared.ask.members')}</h3>
          <p className="field-hint">{t('admin.shared.ask.membersHint')}</p>
          {members.map((m) => (
            <SelectField
              key={m.id}
              id={`shared-start-${m.id}`}
              label={t('admin.shared.ask.member', { name: m.name, email: m.email })}
              value={chosen[m.id] ?? m.access}
              onChange={(access) => setChosen((now) => ({ ...now, [m.id]: access as LibraryAccess }))}
              options={options}
              hint={m.disabled ? t('admin.shared.ask.disabled') : undefined}
            />
          ))}
        </>
      )}
      <CheckField
        id="shared-start-locations"
        checked={locations}
        onChange={(e) => setLocations(e.target.checked)}
        label={
          <>
            {t('admin.shared.locations')} <span className="row-sub">{t('admin.shared.locationsHint')}</span>
          </>
        }
      />
      {act.reauth && <ReauthPrompt />}
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="primary"
          busy={act.pending}
          busyText={t('busy.saving')}
          onClick={() => void onStart({ locations, access: members.map((m) => ({ userId: m.id, access: chosen[m.id] ?? m.access })) })}
        >
          {t('admin.shared.ask.yes')}
        </Button>
      </div>
    </Dialog>
  )
}
