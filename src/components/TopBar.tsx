import type { RefObject } from 'react'
import { Icon } from './Icon'

type Props = {
  query: string
  inputRef: RefObject<HTMLInputElement | null>
  onQueryChange: (query: string) => void
  onFiles: (files: FileList | null) => void
}

export function TopBar({ query, inputRef, onQueryChange, onFiles }: Props) {
  return (
    <header className="topbar">
      <label className="search">
        <Icon name="search" />
        <span className="sr-only">Search photos</span>
        <input
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder="Search by name or album"
        />
        <kbd>⌘ K</kbd>
      </label>
      <input
        ref={inputRef}
        className="file-input"
        type="file"
        accept="image/*"
        multiple
        onChange={(e) => onFiles(e.target.files)}
      />
      <button className="upload-btn" onClick={() => inputRef.current?.click()}>
        <Icon name="upload" />
        <span>Add photos</span>
      </button>
    </header>
  )
}
