import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import { COMMAND_IDS, COMMANDS, isCharacterKey, isMacPlatform, SCOPES, setSingleKeys, type Combo, type CommandId } from '../keys/shortcuts'
import { useSingleKeys } from '../keys/useShortcuts'
import { usePeopleShown } from '../ml/state'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Dialog } from '../ui/Dialog'
import { Toggle } from '../ui/Toggle'
import './Shortcuts.css'

const SYMBOLS: Record<string, string> = { ArrowLeft: '←', ArrowRight: '→', ArrowUp: '↑', ArrowDown: '↓' }

/** A command's keys, those with the same modifiers together: "Shift ← → ↑ ↓". */
function Keys({ id, single }: { id: CommandId; single: boolean }) {
  const { t } = useTranslation()
  const mac = isMacPlatform()
  const name = (key: string) => {
    if (SYMBOLS[key]) return SYMBOLS[key]
    if (key === ' ') return t('keys.name.space')
    if (key === 'Escape') return t('keys.name.escape')
    if (key === 'PageUp') return t('keys.name.pageUp')
    if (key === 'PageDown') return t('keys.name.pageDown')
    if (key === 'click') return t('keys.name.click')
    return key.length === 1 ? key.toUpperCase() : key
  }
  const groups = new Map<string, { first: Combo; keys: string[]; off: boolean }>()
  for (const combo of COMMANDS[id].combos) {
    const off = !single && (combo.after !== undefined || isCharacterKey(combo))
    const group = `${combo.after}${!!combo.mod}${!!combo.shift}${!!combo.alt}${off}`
    const found = groups.get(group)
    if (found) found.keys.push(combo.key)
    else groups.set(group, { first: combo, keys: [combo.key], off })
  }
  return [...groups.entries()].map(([group, { first, keys, off }]) => (
    <span key={group} className={cx('shortcuts__combo', off && 'is-off')}>
      {first.after && (
        <>
          <kbd>{first.after.toUpperCase()}</kbd> {t('keys.then')}{' '}
        </>
      )}
      {first.mod && <kbd>{mac ? t('keys.name.modMac') : t('keys.name.mod')}</kbd>}
      {first.alt && <kbd>{mac ? t('keys.name.altMac') : t('keys.name.alt')}</kbd>}
      {first.shift && <kbd>{t('keys.name.shift')}</kbd>}
      {keys.map((key) => (
        <kbd key={key}>{name(key)}</kbd>
      ))}
    </span>
  ))
}

/** The list of shortcuts, drawn from the list the handlers use, and the switch for the single-key ones. */
export function ShortcutsDialog({ server, onClose }: { server: boolean; onClose: () => void }) {
  const { t } = useTranslation()
  const title = useId()
  const single = useSingleKeys()
  const people = usePeopleShown()
  return (
    <Dialog open onClose={onClose} labelledBy={title} className="shortcuts">
      <h2 id={title}>{t('keys.title')}</h2>
      <Toggle checked={single} onChange={setSingleKeys} label={t('keys.single')} />
      <p className="field-hint">{t('keys.singleHint')}</p>
      <div className="shortcuts__list" tabIndex={0} role="region" aria-label={t('keys.list')}>
        {SCOPES.filter((scope) => scope !== 'people' || (server && people)).map((scope) => (
          <section key={scope}>
            <h3>{t(`keys.scope.${scope}`)}</h3>
            <dl>
              {COMMAND_IDS.filter((id) => COMMANDS[id].scope === scope && (server || !COMMANDS[id].server)).map((id) => (
                <div key={id} className="shortcuts__row" data-command={id}>
                  <dt>{t(`keys.cmd.${id}`)}</dt>
                  <dd>
                    <Keys id={id} single={single} />
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
      <div className="dialog-actions">
        <Button variant="primary" onClick={onClose}>
          {t('keys.done')}
        </Button>
      </div>
    </Dialog>
  )
}
