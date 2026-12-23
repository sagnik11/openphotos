import { useTranslation } from 'react-i18next'
import { setShortcutsHelp } from '../../keys/help'
import { setSingleKeys } from '../../keys/shortcuts'
import { useSingleKeys } from '../../keys/useShortcuts'
import { Button } from '../../ui/Button'
import { Toggle } from '../../ui/Toggle'
import { Panel } from './shared'

/** The single-key shortcuts can be turned off (WCAG 2.1.4); kept on this device, as the view and grouping are. */
export function KeyboardSection() {
  const { t } = useTranslation()
  const single = useSingleKeys()
  return (
    <Panel id="account-keyboard" title={t('keys.panel')}>
      <Toggle checked={single} onChange={setSingleKeys} label={t('keys.single')} />
      <p className="field-hint">{t('keys.singleHint')}</p>
      <Button onClick={() => setShortcutsHelp(true)}>{t('keys.show')}</Button>
    </Panel>
  )
}
