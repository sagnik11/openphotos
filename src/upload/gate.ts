import { AbortedError } from './transport'

/** What a request (or a file to read) takes from a `Gate`. */
export type Ask = { size: number; large: boolean }

export type Room = {
  /** How many may be inside at once, */
  count: number
  /** and how many bytes together. One that is larger than this goes in alone. */
  bytes: number
  /** How many of them may belong to large files. */
  large: number
  /** While fewer small ones than this are inside, a waiting small one goes before the large ones. */
  smallFirst: number
}

type Waiter = { ask: Ask; enter: () => void }

/** A semaphore whose room can change at any time (call `wake` when it grew). Whoever came first goes first. */
export class Gate {
  used = 0
  private bytes = 0
  private large = 0
  private readonly waiters: Waiter[] = []
  private readonly room: () => Room

  constructor(room: () => Room) {
    this.room = room
  }

  get waiting() {
    return this.waiters.length
  }

  acquire(ask: Ask, signal: AbortSignal): Promise<void> {
    if (signal.aborted) return Promise.reject(new AbortedError())
    return new Promise<void>((resolve, reject) => {
      const onAbort = () => {
        const at = this.waiters.indexOf(waiter)
        if (at !== -1) this.waiters.splice(at, 1)
        reject(new AbortedError())
        this.wake() // it may have been the one the others waited behind
      }
      const waiter: Waiter = {
        ask,
        enter: () => {
          signal.removeEventListener('abort', onAbort)
          resolve()
        },
      }
      signal.addEventListener('abort', onAbort, { once: true })
      this.waiters.push(waiter)
      this.wake()
    })
  }

  release(ask: Ask) {
    this.used--
    this.bytes -= ask.size
    if (ask.large) this.large--
    this.wake()
  }

  /** Lets in everyone there is room for. */
  wake() {
    for (;;) {
      const at = this.next()
      if (at === -1) return
      const [{ ask, enter }] = this.waiters.splice(at, 1)
      this.used++
      this.bytes += ask.size
      if (ask.large) this.large++
      enter()
    }
  }

  private next(): number {
    if (this.waiters.length === 0) return -1
    const room = this.room()
    if (this.used >= room.count) return -1
    let at = this.used - this.large < room.smallFirst ? this.waiters.findIndex((w) => !w.ask.large) : -1
    if (at === -1) at = this.waiters.findIndex((w) => !w.ask.large || this.large < room.large)
    if (at === -1) return -1
    // The next one does not fit yet: nobody overtakes it, or it might wait forever.
    return this.used > 0 && this.bytes + this.waiters[at].ask.size > room.bytes ? -1 : at
  }
}
