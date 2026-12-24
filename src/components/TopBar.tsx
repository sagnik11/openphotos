import { useRef, useState, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import { isMacPlatform } from '../keys/shortcuts'
import type { UploadInput } from '../upload/engine'
import { ACCEPT, fromFileList, supportsFolderPick } from '../upload/files'
import { Button } from '../ui/Button'
import { Menu } from '../ui/Menu'
import { VisuallyHidden } from '../ui/VisuallyHidden'
import { Icon } from './Icon'

type Props = {
  query: string
  inputRef: RefObject<HTMLInputElement | null>
  searchRef: RefObject<HTMLInputElement | null>
  onQueryChange: (query: string) => void
  /** Enter, with the text in the box. */
  onSearch: (text: string) => void
  /** Photos can be found by what is in them. */
  describes: boolean
  onFiles: (files: File[]) => void
  /**
   * Set when an OpenPhotos server is available: the button becomes an Upload menu (files, folder) and chosen
   * files go to the upload queue instead of `onFiles` (the browser-only library).
   */
  uploads?: { onInputs: (inputs: UploadInput[]) => void }
}

export function TopBar({ query, inputRef, searchRef, onQueryChange, onSearch, describes, onFiles, uploads }: Props) {
  const { t } = useTranslation()
  const folderRef = useRef<HTMLInputElement>(null)
  // The page's address follows the typing a little later: until it has, the box shows what was typed.
  const [draft, setDraft] = useState<string | null>(null)
  if (draft !== null && draft === query) setDraft(null)
  const folders = uploads !== undefined && supportsFolderPick()
  return (
    <header className="topbar">
      <label className="search">
        <Icon name="search" />
        <VisuallyHidden>{t('search.label')}</VisuallyHidden>
        <input
          ref={searchRef}
          value={draft ?? query}
          onChange={(e) => {
            setDraft(e.target.value)
            onQueryChange(e.target.value)
          }}
          onBlur={() => setDraft(null)}
          onKeyDown={(e) => {
            // Not the Enter that takes a word from an input method.
            if (e.key !== 'Enter' || e.nativeEvent.isComposing) return
            onSearch(e.currentTarget.value)
            // The on-screen keyboard makes room for what is found.
            if (describes && window.matchMedia?.('(pointer: coarse)').matches) e.currentTarget.blur()
          }}
          enterKeyHint="search"
          placeholder={describes ? t('search.placeholderDescribe') : t('search.placeholder')}
        />
        <kbd aria-hidden="true">{isMacPlatform() ? t('shortcut.mac') : t('shortcut.other')}</kbd>
      </label>
      <input
        ref={inputRef}
        className="file-input"
        type="file"
        accept={uploads ? ACCEPT : 'image/*'}
        multiple
        onChange={(e) => {
          // Copy first: clearing the value empties the live FileList and lets the same file be picked again.
          const files = Array.from(e.target.files ?? [])
          e.target.value = ''
          if (uploads) uploads.onInputs(fromFileList(files))
          else onFiles(files)
        }}
      />
      {folders && (
        <input
          ref={folderRef}
          className="file-input"
          type="file"
          multiple
          aria-hidden="true"
          tabIndex={-1}
          {...{ webkitdirectory: '' }}
          onChange={(e) => {
            const files = Array.from(e.target.files ?? [])
            e.target.value = ''
            uploads?.onInputs(fromFileList(files))
          }}
        />
      )}
      {uploads ? (
        <Menu
          label={t('upload.menu.label')}
          variant="primary"
          align="end"
          className="upload-menu"
          icon={<Icon name="upload" />}
          items={[
            { id: 'files', label: t('upload.menu.files'), icon: <Icon name="photos" />, onSelect: () => inputRef.current?.click() },
            ...(folders
              ? [{ id: 'folder', label: t('upload.menu.folder'), icon: <Icon name="folder" />, onSelect: () => folderRef.current?.click() }]
              : []),
          ]}
        />
      ) : (
        <Button variant="primary" className="upload-btn" onClick={() => inputRef.current?.click()}>
          <Icon name="upload" />
          <span>{t('action.addPhotos')}</span>
        </Button>
      )}
    </header>
  )
}
