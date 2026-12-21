import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { ThumbLoaderProvider, useThumbLoader } from '../grid/thumbLoader'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { PhotoCard } from './PhotoCard'

type Props = {
  photos: Photo[]
  selected: string[]
  onOpen: (photo: Photo) => void
  onToggleSelect: (id: string) => void
  onToggleFavorite: (id: string) => void
  /** Server library: more pages exist; `onLoadMore` fetches the next when the end is about two screens away. */
  paging?: { hasMore: boolean; onLoadMore: () => void }
  onRetry?: (id: string) => void
}

/** The next page is asked for when the end of the grid is within this margin (about two screens). */
export const SENTINEL_MARGIN = '0px 0px 200% 0px'

function Sentinel({ onLoadMore }: { onLoadMore: () => void }) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  const latest = useRef(onLoadMore)
  useEffect(() => {
    latest.current = onLoadMore
  })
  const observable = typeof IntersectionObserver !== 'undefined'
  useEffect(() => {
    const element = ref.current
    if (!element || !observable) return
    const observer = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && latest.current(), {
      rootMargin: SENTINEL_MARGIN,
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [observable])
  if (!observable) {
    return (
      <div className="grid-more">
        <Button onClick={onLoadMore}>{t('library.loadMore')}</Button>
      </div>
    )
  }
  return <div ref={ref} className="grid-sentinel" data-testid="grid-sentinel" aria-hidden="true" />
}

export function PhotoGrid({ photos, selected, paging, onRetry, ...handlers }: Props) {
  const loader = useThumbLoader()
  return (
    <ThumbLoaderProvider value={loader}>
      {/* The server library loads in pages, so it lays out in rows: a new page adds rows at the end instead
          of re-flowing the columns above (the browser-only library keeps its masonry columns). */}
      <div className={paging ? 'photo-grid photo-grid--rows' : 'photo-grid'}>
        {photos.map((photo, index) => (
          <PhotoCard
            key={photo.id}
            photo={photo}
            index={index}
            selected={selected.includes(photo.id)}
            onRetry={onRetry}
            {...handlers}
          />
        ))}
      </div>
      {/* Keyed by length so a page that did not fill the margin asks for the next one. */}
      {paging?.hasMore && <Sentinel key={photos.length} onLoadMore={paging.onLoadMore} />}
    </ThumbLoaderProvider>
  )
}
