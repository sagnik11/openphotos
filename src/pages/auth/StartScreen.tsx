import { useTranslation } from 'react-i18next'
import { START_STEPS, type StartProgress, type StartStep } from '../../auth/session'
import { Icon } from '../../components/Icon'
import { useDelayed } from '../../ui/useDelayed'
import { VisuallyHidden } from '../../ui/VisuallyHidden'

/** A step that takes longer than this gets a word about the server starting. */
export const SLOW_STEP_MS = 5000

/** The steps of opening the app, each done, running, waiting or failed. `failed` marks the current one. */
export function StartSteps({ current, failed = false }: { current: StartStep; failed?: boolean }) {
  const { t } = useTranslation()
  const at = START_STEPS.indexOf(current)
  return (
    <ol className="start-steps">
      {START_STEPS.map((step, i) => {
        const state = i < at ? 'done' : i > at ? 'waiting' : failed ? 'failed' : 'running'
        return (
          <li key={step} data-state={state}>
            <span className="start-steps__mark" aria-hidden="true">
              {state === 'done' && <Icon name="check" />}
              {state === 'failed' && <Icon name="close" />}
              {state === 'running' && <span className="spinner" />}
            </span>
            {t(`start.step.${step}`)}
            <VisuallyHidden> ({t(`start.state.${state}`)})</VisuallyHidden>
          </li>
        )
      })}
    </ol>
  )
}

/** One step's waiting time restarts with the step, so the note is about this step. */
function Note({ progress }: { progress: StartProgress }) {
  const { t } = useTranslation()
  const slow = useDelayed(true, SLOW_STEP_MS)
  const note =
    progress.trouble === 'starting'
      ? t('start.note.starting')
      : progress.trouble === 'unreachable'
        ? t('start.note.unreachable')
        : slow
          ? t('start.note.slow')
          : null
  // The one live region: it speaks the step, then the note when there is one.
  return (
    <p role="status" className="start-note">
      {note ?? <VisuallyHidden>{t(`start.step.${progress.step}`)}</VisuallyHidden>}
    </p>
  )
}

/**
 * Shown while the client finds out whether there is a server, who is signed in and whether their library is ready. The
 * steps are the bootstrap's own (`START_STEPS`). Nothing shows for the first moment, so a fast start does not flicker.
 */
export function StartScreen({ progress = { step: 'connect', trouble: null } }: { progress?: StartProgress }) {
  const { t } = useTranslation()
  const visible = useDelayed(true)
  if (!visible) return null
  return (
    <div className="auth-shell auth-shell--start">
      <main id="top" className="start" aria-busy="true">
        <h1 className="brand brand--static">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          {t('app.name')}
        </h1>
        <StartSteps current={progress.step} />
        <Note key={progress.step} progress={progress} />
      </main>
    </div>
  )
}
