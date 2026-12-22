import { hashBlob } from './hashCore'

export type HashRequest =
  | { type: 'hash'; id: number; file: Blob; wantSha: boolean; gentle: boolean }
  | { type: 'abort'; id: number }

export type HashReply =
  | { type: 'result'; id: number; sha256: string | null; fingerprint: string }
  | { type: 'error'; id: number; aborted: boolean; message: string }

// The app is compiled with the DOM lib, so the worker scope is typed by hand.
const scope = self as unknown as {
  onmessage: ((event: MessageEvent<HashRequest>) => void) | null
  postMessage: (reply: HashReply) => void
}

const running = new Map<number, { aborted: boolean }>()

scope.onmessage = async (event) => {
  const message = event.data
  if (message.type === 'abort') {
    const flag = running.get(message.id)
    if (flag) flag.aborted = true
    return
  }
  const flag = { aborted: false }
  running.set(message.id, flag)
  try {
    const { sha256, fingerprint } = await hashBlob(message.file, { wantSha: message.wantSha, gentle: message.gentle, signal: flag })
    scope.postMessage({ type: 'result', id: message.id, sha256, fingerprint })
  } catch (error) {
    const aborted = flag.aborted || (error instanceof DOMException && error.name === 'AbortError')
    scope.postMessage({
      type: 'error',
      id: message.id,
      aborted,
      message: error instanceof Error ? error.message : String(error),
    })
  } finally {
    running.delete(message.id)
  }
}
