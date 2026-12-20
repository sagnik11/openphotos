import { Icon } from './Icon'

type Props = {
  query: string
  onClearSearch: () => void
  onAddPhotos: () => void
}

export function EmptyState({ query, onClearSearch, onAddPhotos }: Props) {
  return (
    <div className="empty">
      <Icon name={query ? 'search' : 'photos'} />
      <h2>{query ? 'Nothing found' : 'Your library is quiet'}</h2>
      <p>
        {query
          ? `No photos match “${query}”. Try a different name or album.`
          : 'Add a few photos and they’ll appear here, ready to organize.'}
      </p>
      {query ? (
        <button onClick={onClearSearch}>Clear search</button>
      ) : (
        <button onClick={onAddPhotos}>Add photos</button>
      )}
    </div>
  )
}
