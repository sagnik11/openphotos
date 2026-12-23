import { useEffect, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import type { ShownKit } from '../../auth/api'
import { Button } from '../../ui/Button'
import { kitParts } from './setupSteps'

function kitDocument(kit: ShownKit): string {
  const { prefix, groups } = kitParts(kit.kit)
  return [
    'OpenPhotos recovery kit',
    '',
    `Created: ${new Date().toISOString().slice(0, 10)}`,
    `Key ID: ${kit.masterKeyId}`,
    `Instance: ${kit.instanceId}`,
    '',
    kit.kit,
    '',
    `Prefix: ${prefix}`,
    ...groups.map((g, i) => `Group ${i + 1}: ${g}`),
    '',
    kit.warning,
    '',
  ].join('\n')
}

/** A recovery kit the server just made, with buttons that save and print it. It is shown once and only held in memory. */
export function KitSheet({ kit }: { kit: ShownKit }) {
  const { t } = useTranslation()
  const download = useMemo(() => URL.createObjectURL(new Blob([kitDocument(kit)], { type: 'text/plain' })), [kit])
  useEffect(() => () => URL.revokeObjectURL(download), [download])
  const { prefix, groups } = kitParts(kit.kit)
  return (
    <>
      <section className="kit-sheet" aria-label={t('setup.kit.sheet')}>
        <h2 className="kit-print-title">{t('setup.kit.printTitle')}</h2>
        <p className="kit-meta">
          {t('setup.kit.keyId')}: <code>{kit.masterKeyId}</code>
        </p>
        <p className="kit-prefix">
          {t('setup.kit.prefix')}: <code>{prefix}</code>
        </p>
        <ol className="kit-groups">
          {groups.map((group, i) => (
            <li key={i}>
              <span className="kit-n">{i + 1}</span>
              <code>{group}</code>
            </li>
          ))}
        </ol>
        <p className="kit-warning">{kit.warning}</p>
      </section>
      <div className="auth-actions">
        <a className="btn btn--secondary" href={download} download="openphotos-recovery-kit.txt">
          {t('setup.kit.download')}
        </a>
        <Button onClick={() => window.print()}>{t('setup.kit.print')}</Button>
      </div>
      <p className="auth-notice">{t('setup.kit.noReload')}</p>
    </>
  )
}
