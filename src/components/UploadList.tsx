import { useEffect, useRef, useState, type ReactElement } from 'react'
import { Link } from 'react-router'
import { useTranslation } from 'react-i18next'
import type { LibraryStore } from '../store/types'
import type { UploadItemView } from '../upload/engine'
import type { Tally } from '../upload/tally'

/** Rows drawn at once. Lists up to this long are always there in full. */
const CHUNK = 100
/** Distance from the visible part at which the next rows are drawn. */
const NEAR = '800px 0px'
/** A finished row, for the space that rows not drawn yet take. */
const ROW_REM = 4.4

/** Names asked for at once; the server takes no more in a request. */
const ASK = 500
/** While files are still going up more names may be wanted in a moment, and rows come in by themselves. */
const ASK_WAIT_MS = 3_000

/** The part of the store that knows the photos. */
export type UploadLibrary = Pick<LibraryStore, 'photo' | 'photoState' | 'loadPhotos'>

const UNKNOWN: UploadLibrary = { photo: () => undefined, photoState: () => 'missing', loadPhotos: async () => {} }

/** The photo an upload turned out to be. `openId` is null when there is nothing to open. */
export type MatchProps = { matchName?: string; matchThumb?: string | null; openId?: string | null }

/** Whether the row says which photo the file is the same as. */
const isMatch = (item: UploadItemView, tally: Tally) =>
  item.assetId !== null && ((item.state === 'duplicate' && !item.restored) || tally.copyIds.has(item.id))

/** The same name, also when one computer writes "é" as one character and another as two. */
const sameName = (a: string, b: string) => a.normalize() === b.normalize()

/** "Same as img_111.JPG" with that photo's thumbnail; opens it. */
export function UploadMatch({ name, matchName, matchThumb, openId }: MatchProps & { name: string }) {
  const { t } = useTranslation()
  const same = matchName === undefined || sameName(name, matchName)
  const text = same ? t('upload.status.duplicate') : t('upload.status.sameAs', { name: matchName })
  const chip = <span className="upload-status upload-status--duplicate">{text}</span>
  if (!openId) return chip
  return (
    <Link
      className="upload-match"
      to={{ pathname: '/', search: `?${new URLSearchParams({ open: openId })}` }}
      // Closing the photo goes back to this page (useViewerParam).
      state={{ viewer: true }}
      title={same ? undefined : matchName}
      aria-label={same && matchName !== undefined ? t('upload.row.openMatch', { name: matchName }) : undefined}
    >
      {matchThumb && <img src={matchThumb} alt="" loading="lazy" decoding="async" />}
      {chip}
    </Link>
  )
}

/** Stands for rows that are not drawn yet. */
function Rest({ rows, onNear }: { rows: number; onNear: () => void }) {
  const ref = useRef<HTMLLIElement>(null)
  const near = useRef(onNear)
  useEffect(() => {
    near.current = onNear
  })
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return near.current()
    const observer = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && near.current(), {
      root: ref.current!.closest('.upload-panel__body'),
      rootMargin: NEAR,
    })
    observer.observe(ref.current!)
    return () => observer.disconnect()
  }, [])
  return <li ref={ref} aria-hidden="true" style={{ blockSize: `${rows * ROW_REM}rem` }} />
}

/** Asks for the photos that rows on screen need and the page does not have: up to 500 at a time, in one request. */
function useMatchRows(library: UploadLibrary, busy: boolean, items: UploadItemView[], tally: Tally, isShown: (index: number) => boolean) {
  // Once each: the store lets go of rows when it has thousands, and asking again would push out others in turn.
  const [asked] = useState(() => new Set<string>())
  const unknown = (item: UploadItemView) =>
    isMatch(item, tally) && !asked.has(item.assetId!) && library.photoState(item.assetId!) === 'unknown'
  const first = items.findIndex((item, i) => isShown(i) && unknown(item))
  const ask = () => {
    const ids = new Set<string>()
    for (let i = first; i < items.length && ids.size < ASK; i++) if (unknown(items[i])) ids.add(items[i].assetId!)
    for (const id of ids) asked.add(id)
    if (ids.size > 0) void library.loadPhotos([...ids])
  }
  const latest = useRef(ask)
  useEffect(() => {
    latest.current = ask
  })
  // Counts the requests, so that names wanted meanwhile start the next wait.
  const [round, setRound] = useState(0)
  const wanted = first >= 0
  useEffect(() => {
    if (!wanted) return
    const timer = setTimeout(
      () => {
        latest.current()
        setRound((n) => n + 1)
      },
      busy ? ASK_WAIT_MS : 0,
    )
    return () => clearTimeout(timer)
  }, [wanted, busy, round])
}

type ListProps = {
  items: UploadItemView[]
  tally: Tally
  busy: boolean
  library?: UploadLibrary
  /** One row, with the photo the file is the same as, if it is. */
  row: (item: UploadItemView, index: number, match: MatchProps | null) => ReactElement
}

/**
 * The files. Of a long list only the parts that were near the visible one are drawn, so 10,000 files are as quick as
 * a hundred; what was drawn once stays, so nothing disappears under the keyboard focus.
 */
export function UploadList({ items, tally, busy, library = UNKNOWN, row }: ListProps) {
  const [shown, setShown] = useState<ReadonlySet<number>>(() => new Set([0]))
  useMatchRows(library, busy, items, tally, (index) => shown.has(Math.floor(index / CHUNK)))

  // What was known of a photo stays, also when the store lets go of its row.
  const [seen] = useState(() => new Map<string, { fileName: string; thumbUrl: string | null }>())
  const matchOf = (item: UploadItemView): MatchProps | null => {
    if (!isMatch(item, tally)) return null
    const id = item.assetId!
    const row = library.photo(id)?.server
    if (row) seen.set(id, { fileName: row.fileName, thumbUrl: row.thumbUrl })
    const media = row ?? seen.get(id)
    return {
      matchName: media?.fileName ?? tally.names.get(id),
      matchThumb: media?.thumbUrl ?? null,
      openId: library.photoState(id) === 'missing' ? null : id,
    }
  }

  const chunks = Array.from({ length: Math.ceil(items.length / CHUNK) }, (_, n) => n)
  return (
    <ul className="upload-list">
      {/* One flat list, so that a row stays the same element when others before it go. */}
      {chunks.flatMap((n) => {
        const from = n * CHUNK
        const to = Math.min(items.length, from + CHUNK)
        if (!shown.has(n)) return <Rest key={`rest-${n}`} rows={to - from} onNear={() => setShown((s) => new Set(s).add(n))} />
        return items.slice(from, to).map((item, i) => row(item, from + i, matchOf(item)))
      })}
    </ul>
  )
}
