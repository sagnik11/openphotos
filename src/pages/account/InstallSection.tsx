import { useTranslation } from 'react-i18next'
import { install, useInstallWay } from '../../pwa/install'
import { Button } from '../../ui/Button'
import { Panel } from './shared'

/** How to put OpenPhotos on this device: a button where the browser offers it, the steps where it does not. */
export function InstallSection() {
  const { t } = useTranslation()
  const way = useInstallWay()
  return (
    <Panel id="account-install" title={t('install.title')}>
      {way === 'installed' ? (
        <p className="panel-lead">{t('install.done')}</p>
      ) : (
        <>
          <p className="panel-lead">{t('install.body')}</p>
          {way === 'button' && (
            <Button variant="primary" onClick={() => void install()}>
              {t('install.action')}
            </Button>
          )}
          {way === 'ios' && (
            <>
              <ol>
                <li>{t('install.ios.share')}</li>
                <li>{t('install.ios.add')}</li>
                <li>{t('install.ios.confirm')}</li>
              </ol>
              <p className="field-hint">{t('install.ios.signIn')}</p>
            </>
          )}
          {way === 'mac' && <p>{t('install.mac')}</p>}
          {way === 'menu' && <p>{t('install.menu')}</p>}
        </>
      )}
    </Panel>
  )
}
