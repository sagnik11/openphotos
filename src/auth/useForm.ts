import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import type { FormProblem } from '../ui/Form'
import { errorText } from './errors'

/**
 * State shared by the auth forms: the problems to list (linked to fields where they belong), how many submits
 * failed (so the error summary takes focus each time), and a pending flag that blocks double submits.
 */
export function useForm() {
  const { t } = useTranslation()
  const [problems, setProblems] = useState<FormProblem[]>([])
  const [attempt, setAttempt] = useState(0)
  const [pending, setPending] = useState(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const fail = useCallback((list: FormProblem[]) => {
    setProblems(list)
    setAttempt((n) => n + 1)
  }, [])

  const fieldErrors: Record<string, string> = {}
  for (const problem of problems) if (problem.fieldId) fieldErrors[problem.fieldId] = problem.message

  /**
   * Validates, then runs `action`. Validation problems and thrown errors both land in the summary; `mapError`
   * can turn a server error into field-level problems.
   */
  const submit = useCallback(
    async (validate: () => FormProblem[], action: () => Promise<void>, mapError?: (error: unknown) => FormProblem[] | null) => {
      if (pending) return
      const found = validate()
      if (found.length > 0) return fail(found)
      setProblems([])
      setPending(true)
      try {
        await action()
      } catch (error) {
        if (mounted.current) fail(mapError?.(error) ?? [{ message: errorText(t, error) }])
      } finally {
        if (mounted.current) setPending(false)
      }
    },
    [fail, pending, t],
  )

  return { problems, attempt, pending, fieldErrors, submit, fail, clear: () => setProblems([]) }
}

/** Moves focus to a heading when the screen or step it belongs to appears (focus management on step changes). */
export function useFocusOnChange(ref: RefObject<HTMLElement | null>, key: unknown, enabled = true) {
  useEffect(() => {
    if (enabled) ref.current?.focus()
    // Only a new key moves focus.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, enabled])
}
