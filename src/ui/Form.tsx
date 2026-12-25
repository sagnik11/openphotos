import { useEffect, useId, useRef, type InputHTMLAttributes, type ReactNode, type Ref, type TextareaHTMLAttributes } from 'react'
import { useTranslation } from 'react-i18next'
import { cx } from './cx'

/** One problem to list in an `ErrorSummary`. With `fieldId` the entry links to (and focuses) that field. */
export type FormProblem = { fieldId?: string; message: string }

type SummaryProps = {
  problems: FormProblem[]
  /** Changes on every failed submit so focus moves to the summary again, even for the same text. */
  attempt: number
}

/**
 * The error summary of a form: after a failed submit it takes focus, announces itself (`role="alert"`) and lists
 * every problem, each linked to its field.
 */
export function ErrorSummary({ problems, attempt }: SummaryProps) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (attempt > 0 && problems.length > 0) ref.current?.focus()
    // Only a new attempt moves focus; edits while the summary is open do not.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt])
  if (problems.length === 0) return null
  return (
    <div ref={ref} className="form-summary" role="alert" tabIndex={-1}>
      <h2>{t('form.summaryTitle', { count: problems.length })}</h2>
      <ul>
        {problems.map((problem, index) => (
          <li key={`${problem.fieldId ?? 'general'}-${index}`}>
            {problem.fieldId ? (
              <a
                href={`#${problem.fieldId}`}
                onClick={(event) => {
                  event.preventDefault()
                  document.getElementById(problem.fieldId!)?.focus()
                }}
              >
                {problem.message}
              </a>
            ) : (
              problem.message
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

type FieldShellProps = {
  id: string
  label: string
  hint?: ReactNode
  error?: string
  children: ReactNode
}

function FieldShell({ id, label, hint, error, children }: FieldShellProps) {
  return (
    <div className={cx('field', error && 'field--invalid')}>
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p className="field-hint" id={`${id}-hint`}>
          {hint}
        </p>
      )}
      {children}
      {error && (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      )}
    </div>
  )
}

const describedBy = (id: string, hint: unknown, error: unknown) =>
  [hint ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean).join(' ') || undefined

type TextFieldProps = Omit<InputHTMLAttributes<HTMLInputElement>, 'id'> & {
  /** Fixed id for deep links from an error summary; generated otherwise. */
  id?: string
  label: string
  hint?: ReactNode
  error?: string
  ref?: Ref<HTMLInputElement>
}

/** A labelled text input with an optional hint and error, wired with `aria-describedby` and `aria-invalid`. */
export function TextField({ id: given, label, hint, error, className, ref, ...rest }: TextFieldProps) {
  const generated = useId()
  const id = given ?? generated
  return (
    <FieldShell id={id} label={label} hint={hint} error={error}>
      <input
        {...rest}
        ref={ref}
        id={id}
        className={cx('input', className)}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
        autoCapitalize={rest.autoCapitalize ?? 'off'}
        spellCheck={rest.spellCheck ?? false}
      />
    </FieldShell>
  )
}

type TextAreaFieldProps = Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, 'id'> & {
  id?: string
  label: string
  hint?: ReactNode
  error?: string
}

export function TextAreaField({ id: given, label, hint, error, className, ...rest }: TextAreaFieldProps) {
  const generated = useId()
  const id = given ?? generated
  return (
    <FieldShell id={id} label={label} hint={hint} error={error}>
      <textarea
        {...rest}
        id={id}
        className={cx('input', 'input--area', className)}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
        spellCheck={false}
      />
    </FieldShell>
  )
}

type CheckFieldProps = Omit<InputHTMLAttributes<HTMLInputElement>, 'id' | 'type'> & {
  id?: string
  label: ReactNode
  error?: string
}

/** A checkbox with a clickable label. */
export function CheckField({ id: given, label, error, ...rest }: CheckFieldProps) {
  const generated = useId()
  const id = given ?? generated
  return (
    <div className={cx('field', 'field--check', error && 'field--invalid')}>
      <input
        {...rest}
        id={id}
        type="checkbox"
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-error` : rest['aria-describedby']}
      />
      <label htmlFor={id}>{label}</label>
      {error && (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      )}
    </div>
  )
}

type SelectFieldProps = {
  id?: string
  label: string
  value: string
  onChange: (value: string) => void
  options: { value: string; label: string }[]
  hint?: ReactNode
  disabled?: boolean
}

export function SelectField({ id: given, label, value, onChange, options, hint, disabled }: SelectFieldProps) {
  const generated = useId()
  const id = given ?? generated
  return (
    <FieldShell id={id} label={label} hint={hint}>
      <select id={id} className="input" disabled={disabled} value={value} onChange={(e) => onChange(e.target.value)} aria-describedby={describedBy(id, hint, null)}>
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </FieldShell>
  )
}
