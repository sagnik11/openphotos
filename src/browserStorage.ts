/** `localStorage`, or null when the browser blocks it: then even naming it throws. */
export function browserStorage(): Storage | null {
  try {
    return localStorage
  } catch {
    return null
  }
}
