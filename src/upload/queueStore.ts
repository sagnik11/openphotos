/**
 * Where the upload queue survives a reload. A `File` cannot be stored, so a record keeps what is needed to
 * recognise the file again (name, size, lastModified, a fingerprint of its content) and the server session to resume.
 */
export type QueueRecord = {
  id: string
  name: string
  size: number
  lastModified: number
  type: string
  relativePath: string | null
  sessionId: string
  partSize: number
  /** From `hashCore.fingerprintOf`: first and last 64 KiB plus the size. */
  fingerprint: string
  /** Milliseconds since the epoch, or null when the server did not say. */
  expiresAt: number | null
  createdAt: number
  /** The album the file goes into when it finishes (absent in records written before albums could be targeted). */
  albumId?: string | null
}

export interface QueueStore {
  list(): Promise<QueueRecord[]>
  put(record: QueueRecord): Promise<void>
  remove(id: string): Promise<void>
}

export class MemoryQueueStore implements QueueStore {
  readonly records = new Map<string, QueueRecord>()
  async list() {
    return [...this.records.values()]
  }
  async put(record: QueueRecord) {
    this.records.set(record.id, { ...record })
  }
  async remove(id: string) {
    this.records.delete(id)
  }
}

const DB_NAME = 'openphotos-uploads'
const STORE = 'queue'

function request<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

/** IndexedDB with no library. Every call resolves quietly to "nothing stored" if the browser refuses (private mode). */
export class IndexedDbQueueStore implements QueueStore {
  private db: Promise<IDBDatabase | null> | null = null

  private open(): Promise<IDBDatabase | null> {
    this.db ??= new Promise((resolve) => {
      try {
        const opening = indexedDB.open(DB_NAME, 1)
        opening.onupgradeneeded = () => opening.result.createObjectStore(STORE, { keyPath: 'id' })
        opening.onsuccess = () => resolve(opening.result)
        opening.onerror = () => resolve(null)
        opening.onblocked = () => resolve(null)
      } catch {
        resolve(null)
      }
    })
    return this.db
  }

  private async run<T>(mode: IDBTransactionMode, fn: (store: IDBObjectStore) => IDBRequest, fallback: T): Promise<T> {
    const db = await this.open()
    if (!db) return fallback
    try {
      return (await request(fn(db.transaction(STORE, mode).objectStore(STORE)))) as T
    } catch {
      return fallback
    }
  }

  list() {
    return this.run('readonly', (s) => s.getAll(), [] as QueueRecord[])
  }
  async put(record: QueueRecord) {
    await this.run('readwrite', (s) => s.put(record) as IDBRequest, undefined)
  }
  async remove(id: string) {
    await this.run('readwrite', (s) => s.delete(id) as IDBRequest, undefined)
  }
}

export function createDefaultQueueStore(): QueueStore {
  return typeof indexedDB === 'undefined' ? new MemoryQueueStore() : new IndexedDbQueueStore()
}
