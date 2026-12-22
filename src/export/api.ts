import { getJson, postJson } from '../api/http'

/**
 * The export routes (OP-064, server/README.md "Export"). An export is a list of parts; the server stores nothing
 * about it, so the plan is kept here and each part is asked for on its own, as often as needed.
 */
export type ExportScope = { kind: 'library' } | { kind: 'album'; albumId: string; name: string } | { kind: 'selection'; assetIds: string[] }

export type PlanPart = { part: number; firstId: string; lastId: string; files: number; bytes: number }

export type ExportPlan = {
  exportId: string
  started: string
  parts: PlanPart[]
  files: number
  bytes: number
  albums: number
  /** Photos of other people in this album or selection: never exported. */
  leftOut: number
  /** Own photos the server has no original of. */
  missing: number
}

export type PartLink = { url: string; expiresAt: string; fileName: string; files: number; bytes: number }

export type Problem = { assetId: string; fileName: string }
export type Progress = { state: 'waiting' | 'sending' | 'sent' | 'stopped'; sent: number; total: number; problem: Problem | null }

export type ExportApi = {
  plan: (scope: ExportScope, partBytes: number, signal?: AbortSignal) => Promise<ExportPlan>
  link: (scope: ExportScope, plan: ExportPlan, part: PlanPart, leaveOut: string[], signal?: AbortSignal) => Promise<PartLink>
  progress: (link: PartLink, signal?: AbortSignal) => Promise<Progress>
}

/** The server's limit on a selection (`MAX_SELECTION`). */
export const MAX_SELECTION = 10_000

const scopeBody = (scope: ExportScope) =>
  scope.kind === 'album' ? { albumId: scope.albumId } : scope.kind === 'selection' ? { assetIds: scope.assetIds } : {}

export const exportApi: ExportApi = {
  plan: (scope, partBytes, signal) => postJson<ExportPlan>('/api/exports/plan', { ...scopeBody(scope), partBytes }, { signal }),
  link: (scope, plan, part, leaveOut, signal) =>
    postJson<PartLink>(
      '/api/exports/links',
      {
        ...scopeBody(scope),
        exportId: plan.exportId,
        started: plan.started,
        part: part.part,
        parts: plan.parts.length,
        firstId: part.firstId,
        lastId: part.lastId,
        leaveOut,
      },
      { signal },
    ),
  progress: (link, signal) => getJson<Progress>(`${link.url.split('?')[0]}/progress`, { signal }),
}
