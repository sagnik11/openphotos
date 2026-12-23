import { useState, type FormEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../../api/http'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { ErrorSummary, TextField, type FormProblem } from '../../ui/Form'

const normaliseGroup = (value: string) => value.replace(/[\s-]/g, '').toUpperCase()

type Props = {
  /** The numbers of the two groups to type. */
  groups: number[]
  submit: (typed: [string, string]) => Promise<void>
  /** After repeated misses the server picks new groups: ask again, so the labels stay right. */
  onMismatch: () => void
  submitLabel: string
  busyText: string
  size?: 'lg'
  /** Buttons before the submit button. */
  children?: ReactNode
}

/** Two groups of a recovery kit, typed back to prove that the owner has it. */
export function KitGroupsForm({ groups, submit, onMismatch, submitLabel, busyText, size, children }: Props) {
  const { t } = useTranslation()
  const form = useForm()
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const [a = 0, b = 0] = groups

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!normaliseGroup(first)) problems.push({ fieldId: 'kit-group-1', message: t('setup.confirm.required', { n: a }) })
        if (!normaliseGroup(second)) problems.push({ fieldId: 'kit-group-2', message: t('setup.confirm.required', { n: b }) })
        return problems
      },
      () => submit([normaliseGroup(first), normaliseGroup(second)]),
      (error) => {
        if (!isApiError(error) || error.code !== 'kit_mismatch') return null
        onMismatch()
        setFirst('')
        setSecond('')
        return [{ fieldId: 'kit-group-1', message: t('error.code.kit_mismatch') }]
      },
    )
  }

  return (
    <form onSubmit={onSubmit} noValidate>
      <ErrorSummary problems={form.problems} attempt={form.attempt} />
      <TextField id="kit-group-1" label={t('setup.confirm.group', { n: a })} autoComplete="off" autoCapitalize="characters" maxLength={12} value={first} onChange={(e) => setFirst(e.target.value)} error={form.fieldErrors['kit-group-1']} />
      <TextField id="kit-group-2" label={t('setup.confirm.group', { n: b })} autoComplete="off" autoCapitalize="characters" maxLength={12} value={second} onChange={(e) => setSecond(e.target.value)} error={form.fieldErrors['kit-group-2']} />
      <div className="auth-actions">
        {children}
        <Button type="submit" variant="primary" size={size} busy={form.pending} busyText={busyText}>
          {submitLabel}
        </Button>
      </div>
    </form>
  )
}
