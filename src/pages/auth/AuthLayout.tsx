import { useRef, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useFocusOnChange } from '../../auth/useForm'
import { cx } from '../../ui/cx'

type Props = {
  title: string
  /** A line under the title. */
  lead?: ReactNode
  /** Changes when the screen changes step, moving focus to the heading. */
  focusKey?: unknown
  /** Move focus to the heading on first render too (steps after the first screen). */
  focusOnMount?: boolean
  wide?: boolean
  children?: ReactNode
}

/** The frame of every screen outside the app shell: sign-in, the setup wizard, invites, resets, status pages. */
export function AuthLayout({ title, lead, focusKey, focusOnMount = false, wide, children }: Props) {
  const { t } = useTranslation()
  const heading = useRef<HTMLHeadingElement>(null)
  useFocusOnChange(heading, focusKey ?? title, focusOnMount || focusKey !== undefined)
  return (
    <div className="auth-shell">
      <main id="top" className={cx('auth-card', wide && 'auth-card--wide')}>
        <div className="brand brand--static">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          {t('app.name')}
        </div>
        <h1 ref={heading} tabIndex={-1}>
          {title}
        </h1>
        {lead && <p className="auth-lead">{lead}</p>}
        {children}
      </main>
    </div>
  )
}
