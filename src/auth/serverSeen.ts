/**
 * Whether a server ever answered at this address in this browser. Then an answer that looks like "there is no server"
 * (a web page or a 404 from something in between, during a deploy or on a hotel network) is not taken at its word:
 * the browser-only library would look like the person's own library, empty, and what they add there reaches no server.
 */
const KEY = 'openphotos.server'

export function serverSeen(): boolean {
  try {
    return localStorage.getItem(KEY) !== null
  } catch {
    return false
  }
}

export function rememberServer() {
  try {
    localStorage.setItem(KEY, '1')
  } catch {
    // Storage is off: nothing is remembered, as before.
  }
}

export function forgetServer() {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // Storage is off.
  }
}
