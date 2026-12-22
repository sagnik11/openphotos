import type { CSSProperties, ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from './Button'
import { cx } from './cx'
import { useDelayed } from './useDelayed'

/** After this long a wait says that it is slow, and why it may be. */
const SLOW_WAIT_MS = 8_000

/** What is on its way, so the page keeps its shape when it arrives. `text` is the label alone. */
type LoadingShape = 'text' | 'timeline' | 'grid' | 'cards' | 'rows' | 'page' | 'stage'

/** The tiles of the timeline's rows, by width: enough variety to read as photos. */
const TIMELINE_ROWS = [
  [3, 2, 3, 4],
  [2, 3, 3, 2, 2],
  [4, 3, 2, 3],
  [2, 2, 3, 2, 3],
]

const times = (count: number, render: (i: number) => ReactNode) => Array.from({ length: count }, (_, i) => render(i))

const rows = (count: number) =>
  times(count, (i) => (
    <span key={i} className="loading__row">
      <span className="skeleton skeleton--title" />
      <span className="skeleton skeleton--line" />
    </span>
  ))

function pictureOf(shape: LoadingShape, count: number | undefined): ReactNode {
  switch (shape) {
    case 'timeline':
      return (
        <>
          <span className="skeleton skeleton--title" />
          {TIMELINE_ROWS.map((row, r) => (
            <span key={r} className="loading__tiles">
              {row.map((grow, i) => (
                <span key={i} className="skeleton" style={{ '--grow': grow } as CSSProperties} />
              ))}
            </span>
          ))}
        </>
      )
    case 'grid':
      return times(count ?? 12, (i) => <span key={i} className="skeleton skeleton--tile" />)
    case 'cards':
      return times(count ?? 6, (i) => (
        <span key={i} className="loading__card">
          <span className="skeleton skeleton--tile" />
          <span className="skeleton skeleton--title" />
          <span className="skeleton skeleton--line" />
        </span>
      ))
    case 'rows':
      return rows(count ?? 3)
    case 'page':
      return (
        <>
          <span className="skeleton skeleton--heading" />
          {rows(count ?? 4)}
        </>
      )
    default:
      return null
  }
}

type LoadingProps = { label: string; shape?: LoadingShape; count?: number; className?: string; quiet?: boolean }

/**
 * The one way to say "this is on its way": a skeleton in the shape of what is coming, and a label that names it. Both
 * wait a moment before they show, so a quick answer does not flicker, and the space is taken from the start. A long
 * wait says that it is one. `quiet`: something else on the page announces it.
 */
export function Loading({ label, shape = 'text', count, className, quiet = false }: LoadingProps) {
  const { t } = useTranslation()
  const due = useDelayed(true)
  const slow = useDelayed(true, SLOW_WAIT_MS)
  const picture = pictureOf(shape, count)
  return (
    <div className={cx('loading', `loading--${shape}`, className)}>
      {picture && (
        <div className="loading__picture" aria-hidden="true">
          {picture}
        </div>
      )}
      <p className="loading__label" role={quiet ? undefined : 'status'}>
        {due && (
          <>
            <span className="spinner" aria-hidden="true" />
            <span>
              {label}
              {slow && ` ${t('loading.slow')}`}
            </span>
          </>
        )}
      </p>
    </div>
  )
}

/** The one way to say "this did not load": what it was, and Try again. `inline` is for a part of a page. */
export function LoadFailed({ message, onRetry, inline = false }: { message: string; onRetry: () => void; inline?: boolean }) {
  const { t } = useTranslation()
  return (
    <div className={inline ? 'inline-alert' : 'library-status'} role="alert">
      <p>{message}</p>
      <Button onClick={onRetry}>{t('error.retry')}</Button>
    </div>
  )
}
