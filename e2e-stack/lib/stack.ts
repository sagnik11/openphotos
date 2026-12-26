import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

/** What e2e-stack/stack.py up wrote: where the stack is and the secrets it was started with. */
export type StackState = {
  baseURL: string
  /** Every mail the stack has sent, as JSON (compose.mail.yml). */
  mailURL: string
  setupToken: string
  bucket: string
  s3Key: string
  s3Secret: string
  /** A short H.264 clip made by the worker image's ffmpeg. */
  clip: string
  /** MPEG-2 clips in MXF and in a program stream, as video cameras write them. */
  mxf: string
  mpg: string
}

export const STATE_FILE = process.env.E2E_STACK_STATE ?? fileURLToPath(new URL('../.stack/stack.json', import.meta.url))

export function loadState(): StackState {
  try {
    return JSON.parse(readFileSync(STATE_FILE, 'utf8')) as StackState
  } catch (error) {
    throw new Error(`No stack state at ${STATE_FILE}. Start the stack first: python3 e2e-stack/stack.py up (${String(error)})`, { cause: error })
  }
}
