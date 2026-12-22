import { useEffect, useReducer, useSyncExternalStore } from 'react'
import { useUser } from '../auth/session'
import { exportApi, type ExportPlan, type ExportScope } from './api'
import { exportRunner } from './runner'

export function useExportRunner() {
  const user = useUser()
  const runner = exportRunner(user.id)
  return { runner, ...useSyncExternalStore(runner.subscribe, runner.getSnapshot) }
}

type PlanState = { for: string; plan: ExportPlan | null; error: unknown }

/** The plan for a scope and part size. While a new size is worked out the last plan stays, marked `loading`. */
export function usePlan(scope: ExportScope, partBytes: number) {
  const [attempt, retry] = useReducer((n: number) => n + 1, 0)
  const key = JSON.stringify([scope, partBytes, attempt])
  const [state, setState] = useReducer((_: PlanState, next: PlanState) => next, { for: '', plan: null, error: null })
  useEffect(() => {
    const abort = new AbortController()
    exportApi.plan(scope, partBytes, abort.signal).then(
      (plan) => setState({ for: key, plan, error: null }),
      (error: unknown) => {
        if (!abort.signal.aborted) setState({ for: key, plan: null, error })
      },
    )
    return () => abort.abort()
    // `key` stands for the scope, the size and the attempt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return { plan: state.plan, error: state.for === key ? state.error : null, loading: state.for !== key, retry }
}
