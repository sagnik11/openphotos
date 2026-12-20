import type { RefObject } from 'react'
import { shortcutLabel } from '../hooks/useSearchShortcut'
import { Icon } from './Icon'

type Props = {
  query: string
  inputRef: RefObject<HTMLInputElement | null>
  searchRef: RefObject<HTMLInputElement | null>
  onQueryChange: (query: string) => void
  onFiles: (files: File[]) => void
}

export function TopBar({ query, inputRef, searchRef, onQueryChange, onFiles }: Props) {
  return (
    <header className="topbar">
      <label className="search">
        <Icon name="search" />
        <span className="sr-only">Search photos</span>
        <input
          ref={searchRef}
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder="Search by name or album"
        />
        <kbd aria-hidden="true">{shortcutLabel()}</kbd>
      </label>
      <input
        ref={inputRef}
        className="file-input"
        type="file"
        accept="image/*"
        multiple
        onChange={(e) => {
          // Copy first: clearing the value empties the live FileList and lets the same file be picked again.
          const files = Array.from(e.target.files ?? [])
          e.target.value = ''
          onFiles(files)
        }}
      />
      <button className="upload-btn" onClick={() => inputRef.current?.click()}>
        <Icon name="upload" />
        <span>Add photos</span>
      </button>
    </header>
  )
}
