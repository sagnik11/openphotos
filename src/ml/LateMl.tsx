import { useEffect, useState, type ComponentType } from 'react'
import { afterFirstPictures } from '../grid/firstPictures'
import { mlState } from './state'

/** Starts smart search and people once the first pictures are there: neither its code nor its request comes before them. */
export function LateMl() {
  const [Root, setRoot] = useState<ComponentType | null>(null)
  useEffect(() => {
    let here = true
    // Without its code (offline) the features stay hidden, as on a server without them.
    const start = () => void import('./MlRoot').then((m) => here && setRoot(() => m.MlRoot), mlState.failed)
    const cancel = afterFirstPictures(start)
    return () => {
      here = false
      cancel()
    }
  }, [])
  return Root && <Root />
}
