import type { UploadSummary } from './engine'
import type { SkipReason } from './files'

export type UploadNotice = {
  /** Changes with every batch the user adds, so the live region speaks each one. */
  id: number
  added: number
  resumed: number
  skipped: Array<{ name: string; reason: SkipReason }>
}

type Translate = (key: string, options?: Record<string, unknown>) => string

const MILESTONES = [25, 50, 75]

/**
 * Decides what the live region says. It speaks at milestones only, never for every percent:
 * a batch was added, overall progress crossed 25, 50 or 75 percent, the network went away or came back,
 * and the queue finished.
 */
export function createAnnouncer(t: Translate) {
  let noticeId = 0
  let milestone = 0
  let busy = false
  let offline = false
  let blocked = false

  return function next(summary: UploadSummary, notice: UploadNotice | null): string | null {
    const parts: string[] = []

    if (notice && notice.id !== noticeId) {
      noticeId = notice.id
      parts.push(
        t('upload.notice.summary', { added: notice.added, resumed: notice.resumed, skipped: notice.skipped.length }),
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
        t('upload.announce.finished', { done: summary.done, duplicate: summary.duplicate, failed: summary.failed }),
      )
    }
    busy = summary.busy

    return parts.length ? parts.join(' ') : null
  }
}
