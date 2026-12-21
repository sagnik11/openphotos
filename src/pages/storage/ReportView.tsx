import { useTranslation } from 'react-i18next'
import type { CheckReport, StepStatus } from '../../auth/api'
import { cx } from '../../ui/cx'

/** Text and a glyph for each status, so the meaning never rests on colour alone. */
const GLYPH: Record<StepStatus, string> = { ok: '✓', info: 'i', warn: '!', fail: '✕', unknown: '?', skipped: '–' }

/** The result of the bucket checks: one row per step with its status, message and what to do about it. */
export function ReportView({ report, headingLevel = 3 }: { report: CheckReport; headingLevel?: 2 | 3 }) {
  const { t } = useTranslation()
  const Heading = `h${headingLevel}` as 'h2' | 'h3'
  return (
    <section className="check-report" aria-label={t('storage.report.label')}>
      <Heading className="check-report-title">{t(`storage.overall.${report.overall}`)}</Heading>
      <ul>
        {report.results.map((step) => (
          <li key={step.id} className={cx('check-step', `check-step--${step.status}`)}>
            <span className="check-badge">
              <span aria-hidden="true">{GLYPH[step.status]}</span> {t(`storage.status.${step.status}`)}
            </span>
            <div>
              <strong>{step.title}</strong>
              <p>{step.message}</p>
              {step.remediation && (
                <p className="check-remedy">
                  <span>{t('storage.report.whatToDo')}</span> {step.remediation}
                </p>
              )}
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}
