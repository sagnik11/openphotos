import type { UploadSummary } from './engine'
import type { SkippedFile } from './files'
import type { LeftOut, Tally } from './tally'

export type UploadNotice = {
  /** Changes with every batch the user adds, so the live region speaks each one. */
  id: number
  added: number
  resumed: number
  skipped: SkippedFile[]
}

type Translate = (key: string, options?: Record<string, unknown>) => string

const MILESTONES = [25, 50, 75]

/**
 * Decides what the live region says. It speaks at milestones only, never for every percent:
 * a batch was added, overall progress crossed 25, 50 or 75 percent, the network went away or came back,
 * the queue finished, and the server has the uploaded files ready.
 */
export function createAnnouncer(t: Translate) {
  let noticeId = 0
  let milestone = 0
  let busy = false
  let offline = false
  let blocked = false
  let preparing = false

  return function next(
    summary: UploadSummary,
    notice: UploadNotice | null,
    processing = 0,
    settled = 0,
    counts?: Pick<Tally, 'uploaded' | 'restored' | 'already' | 'copies' | 'failed'> & LeftOut,
  ): string | null {
    const parts: string[] = []

    if (notice && notice.id !== noticeId) {
      noticeId = notice.id
      parts.push(
        t('upload.notice.summary', {
          added: notice.added,
          resumed: notice.resumed,
          skipped: notice.skipped.filter((s) => s.reason !== 'side-file').length,
        }),
      )
    }

    if (summary.offline !== offline) {
      offline = summary.offline
      if (offline) parts.push(t('upload.announce.offline'))
      else parts.push(t('upload.announce.online'))
    }

    const nowBlocked = summary.storage !== null && summary.busy
    if (nowBlocked !== blocked) {
      if (nowBlocked) parts.push(t('upload.announce.noStorage'))
      else if (summary.busy) parts.push(t('upload.announce.storageBack'))
      blocked = nowBlocked
    }

    if (summary.busy) {
      const reached = MILESTONES.filter((m) => summary.percent >= m).pop() ?? 0
      if (reached > milestone) parts.push(t('upload.announce.progress', { percent: reached }))
      milestone = reached
    } else {
      milestone = 0
    }

    if (busy && !summary.busy) {
      parts.push(
        t('upload.announce.finished', {
          done: counts?.uploaded ?? summary.done,
          restored: counts?.restored ?? 0,
          copies: counts?.copies ?? 0,
          duplicate: counts?.already ?? summary.duplicate,
          failed: summary.failed,
          skipped: counts?.skipped ?? 0,
          removed: counts?.removed ?? 0,
        }),
      )
    }
    busy = summary.busy

    // Once, when the last of them is ready; not while more files are still going up.
    if (processing > 0) preparing = true
    else if (preparing && !summary.busy) {
      preparing = false
      // None left at all: the finished files were cleared from the list.
      if (settled > 0) parts.push(t('upload.announce.ready'))
    }

    return parts.length ? parts.join(' ') : null
  }
}
