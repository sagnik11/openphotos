/**
 * Where a move in album order lands (OP-041): the server takes "put these in front of that one", so both the keys and
 * drag and drop come down to choosing that anchor. `null` is the end; `undefined` means nothing would change.
 */
export type MoveStep = 'start' | 'earlier' | 'later' | 'end'

/** The order after putting `moved` (kept in their order) in front of `before`. */
export function moveInOrder(order: readonly string[], moved: ReadonlySet<string>, before: string | null): string[] {
  const taken = order.filter((id) => moved.has(id))
  const rest = order.filter((id) => !moved.has(id))
  const at = before === null ? rest.length : rest.indexOf(before)
  return at < 0 ? [...order] : [...rest.slice(0, at), ...taken, ...rest.slice(at)]
}

const changes = (order: readonly string[], moved: ReadonlySet<string>, before: string | null) =>
  moveInOrder(order, moved, before).some((id, i) => id !== order[i])

/** The anchor of a step by key or button. Photos that are apart are gathered at the first (or last) of them. */
export function stepAnchor(order: readonly string[], moved: ReadonlySet<string>, step: MoveStep): string | null | undefined {
  const first = order.findIndex((id) => moved.has(id))
  if (first < 0) return undefined
  let last = order.length - 1
  while (!moved.has(order[last]!)) last--
  const unmoved = (from: number, by: 1 | -1) => {
    for (let i = from; i >= 0 && i < order.length; i += by) if (!moved.has(order[i]!)) return i
    return -1
  }
  let before: string | null
  if (step === 'end') before = null
  else if (step === 'start') before = order[unmoved(0, 1)] ?? null
  else if (step === 'earlier') {
    const previous = unmoved(first - 1, -1)
    before = order[previous >= 0 ? previous : unmoved(0, 1)] ?? null
  } else {
    const next = unmoved(last + 1, 1)
    const after = next < 0 ? -1 : unmoved(next + 1, 1)
    before = after < 0 ? null : order[after]!
  }
  return changes(order, moved, before) ? before : undefined
}

/** The anchor of a drop on the item at `over`: in front of it, or (`after`) behind it. */
export function dropAnchor(order: readonly string[], moved: ReadonlySet<string>, over: number, after: boolean): string | null | undefined {
  let at = after ? over + 1 : over
  while (at < order.length && moved.has(order[at]!)) at++
  const before = order[at] ?? null
  return changes(order, moved, before) ? before : undefined
}
