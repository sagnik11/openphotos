import type { BringBack, HeldFiles } from '../../auth/api'

const SHOW_DONE_MS = 7 * 24 * 3_600_000

/** Whether there is anything to say: files without a photo, or a run that goes on or has ended lately. */
export function hasHeldNews(held: HeldFiles | null | undefined, run: BringBack | null | undefined): boolean {
  if (held) return true
  return !!run && (run.state !== 'done' || Date.now() - Date.parse(run.finishedAt ?? '') < SHOW_DONE_MS)
}
