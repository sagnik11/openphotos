import type { KeyStatus, ProcessKeys } from '../../auth/api'

export type ExternalStep = {
  /** 1 make a key and add it as the second secret, 3 confirm its kit, 4 make it the main secret, 5 finish. */
  step: 1 | 3 | 4 | 5
  /** The API has the new key, and the worker has not started with it yet. */
  workerWaits: boolean
  /** The second secret holds the key that is already in use. */
  sameKey: boolean
}

const only = (keys: ProcessKeys | null | undefined, id: string | null | undefined) =>
  !!keys && !!id && keys.keyId === id && keys.nextKeyId === null && keys.nextProblem === null

/**
 * Where a rotation of a master key that is a secret stands, from what the server and the worker say they were started
 * with. Only a guide for the owner: the server checks the same again before it does anything.
 */
export function externalStep(status: KeyStatus): ExternalStep {
  const api = status.externalKeys?.api
  const worker = status.externalKeys?.worker
  const next = api?.nextKeyId ?? null
  if (status.rotation === 'committed') {
    return { step: only(api, status.masterKeyId) && only(worker, status.masterKeyId) ? 5 : 4, workerWaits: false, sameKey: false }
  }
  const sameKey = next !== null && next === status.masterKeyId
  if (status.rotation === null && (next === null || sameKey)) return { step: 1, workerWaits: false, sameKey }
  return { step: 3, workerWaits: next !== null && worker?.nextKeyId !== next && worker?.keyId !== next, sameKey: false }
}
