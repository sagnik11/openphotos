/** The faces of the photo in the viewer, asked for once for its row of people and the boxes over it. */
import { useEffect, useState } from 'react'
import { mlState, onPeopleChanged, peopleWork } from '../ml/state'
import { getPhotoFaces } from './api'
import type { FaceInPhoto } from './types'

/** Going back a few photos asks for nothing. */
const KEPT = 20
const kept = new Map<string, Promise<FaceInPhoto[]>>()
onPeopleChanged(() => kept.clear())
// Signed out, or people turned off.
mlState.subscribe(() => {
  if (!peopleWork(mlState.get())) kept.clear()
})

function ask(assetId: string): Promise<FaceInPhoto[]> {
  const before = kept.get(assetId)
  if (before) return before
  const asked = getPhotoFaces(assetId)
  kept.set(assetId, asked)
  if (kept.size > KEPT) kept.delete(kept.keys().next().value!)
  asked.catch(() => kept.get(assetId) === asked && kept.delete(assetId))
  return asked
}

/** `faces` null: not here yet, or (`failed`) there was no answer. */
export function usePhotoFaces(assetId: string) {
  const [state, setState] = useState<{ id: string; faces: FaceInPhoto[] | null; failed: boolean }>({ id: assetId, faces: null, failed: false })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let here = true
    ask(assetId).then(
      (faces) => here && setState({ id: assetId, faces, failed: false }),
      () => here && setState({ id: assetId, faces: null, failed: true }),
    )
    return () => {
      here = false
    }
  }, [assetId, attempt])
  const current = state.id === assetId
  return { faces: current ? state.faces : null, failed: current && state.failed, retry: () => setAttempt((n) => n + 1) }
}
