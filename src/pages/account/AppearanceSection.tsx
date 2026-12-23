import { useTranslation } from 'react-i18next'
import { chooseTheme, useThemeChoice } from '../../theme'
import { SegmentedControl } from '../../ui/SegmentedControl'
import { Panel } from './shared'

/** Light or dark, or whatever the device uses; kept in this browser. */
export function AppearanceSection() {
  const { t } = useTranslation()
  const choice = useThemeChoice()
  return (
    <Panel id="account-appearance" title={t('theme.title')}>
      <SegmentedControl
        aria-label={t('theme.title')}
        value={choice}
        onChange={chooseTheme}
        options={[
          { value: 'system', label: t('theme.system') },
          { value: 'light', label: t('theme.light') },
          { value: 'dark', label: t('theme.dark') },
        ]}
      />
      <p className="field-hint">{t('theme.hint')}</p>
    </Panel>
  )
}
