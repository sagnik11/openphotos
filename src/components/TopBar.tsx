import type { RefObject } from 'react'
import { useTranslation } from 'react-i18next'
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
  const { t } = useTranslation()
  return (
    <header className="topbar">
      <label className="search">
        <Icon name="search" />
        <span className="sr-only">{t('search.label')}</span>
        <input
          ref={searchRef}
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder={t('search.placeholder')}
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
        <span>{t('action.addPhotos')}</span>
      </button>
    </header>
  )
}
