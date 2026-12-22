import type { Range } from './adaptive'

/** What the engine needs to choose by itself how much it sends at once. */
export type Adaptive = {
  /** Asked again every second: the person may walk out of the Wi-Fi. */
  range: () => Range
  /** Bytes in flight, over all requests. */
  bytes: number
}

const MB = 1024 * 1024

/** The most parts in flight, and files being sent, at once. The server's own limits are made for two people doing this. */
export const MAX_AT_ONCE = 8
const START_AT = 4
/** A browser opens six connections to an HTTP/1.1 server. Two stay free for the rest of the app. */
const MAX_HTTP1 = 4
/** Someone asked the browser to save data: finish the job, but leave the connection to other things. */
const MAX_SAVE_DATA = 2

export type Surroundings = {
  /** `navigator.connection`, where there is one. Only a hint: what counts is what the uploads measure. */
  connection?: { saveData?: boolean; effectiveType?: string }
  /** `http/1.1`, `h2`, `h3`; empty when the browser does not say. */
  protocol: string
  secure: boolean
}

export function rangeFor({ connection, protocol, secure }: Surroundings): Range {
  // Browsers speak HTTP/2 only over TLS.
  const http1 = protocol ? protocol.startsWith('http/1') : !secure
  let max = http1 ? MAX_HTTP1 : MAX_AT_ONCE
  if (connection?.saveData) max = Math.min(max, MAX_SAVE_DATA)
  const slow = ['slow-2g', '2g', '3g'].includes(connection?.effectiveType ?? '')
  return { min: 1, start: Math.min(max, slow ? 2 : START_AT), max }
}

export function browserAdaptive(): Adaptive {
  const nav = navigator as Navigator & { connection?: Surroundings['connection']; deviceMemory?: number }
  const phone = typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches
  const small = phone || (nav.deviceMemory ?? 8) <= 4
  return {
    range: () => {
      const [page] = performance.getEntriesByType('navigation') as PerformanceNavigationTiming[]
      return rangeFor({
        connection: nav.connection,
        protocol: page?.nextHopProtocol ?? '',
        secure: location.protocol === 'https:',
      })
    },
    bytes: (small ? 32 : 64) * MB,
  }
}
