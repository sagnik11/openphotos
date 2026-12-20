import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { MemoryRouter } from 'react-router'
import { EmptyState } from '../components/EmptyState'
import { NotFound } from '../components/NotFound'
import { SelectionBar } from '../components/SelectionBar'
import { Sidebar } from '../components/Sidebar'
import { TabBar } from '../components/TabBar'
import { TopBar } from '../components/TopBar'
import { summarize } from '../upload/addFiles'
import { activeLocale, formatDate } from './format'
import { DEFAULT_LOCALE, PSEUDO_LOCALE, i18n } from './index'
import { pseudoLocalizeMessage } from './pseudo'
import type { Photo } from '../types'

const photo = (id: string): Photo => ({ id, name: 'sunset', url: 'data:,', createdAt: 0, favorite: false, album: 'Imports' })

/**
 * Under the pseudo-locale every ASCII letter is accented, so ASCII letters on screen can only come
 * from text that was never passed through t(). `allowed` lists values that come from data (names, dates).
 */
function untranslated(container: HTMLElement, allowed: string[] = []): string[] {
  const texts: string[] = []
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  for (let node = walker.nextNode(); node; node = walker.nextNode()) texts.push(node.textContent ?? '')
  container.querySelectorAll('[aria-label], [placeholder]').forEach((el) => {
    texts.push(el.getAttribute('aria-label') ?? '', el.getAttribute('placeholder') ?? '')
  })
  return texts
    .map((text) => allowed.reduce((rest, value) => rest.replaceAll(value, ''), text))
    .filter((text) => /[A-Za-z]/.test(text))
}

describe('pseudo-locale (en-XA)', () => {
  beforeEach(async () => {
    await i18n.changeLanguage(PSEUDO_LOCALE)
  })
  afterEach(async () => {
    await i18n.changeLanguage(DEFAULT_LOCALE)
  })

  it('wraps and lengthens messages, and keeps the document language in step', () => {
    const message = pseudoLocalizeMessage('Stored on this device')
    expect(message.startsWith('[')).toBe(true)
    expect(message.endsWith(']')).toBe(true)
    expect(message).not.toMatch(/[A-Za-z]/)
    expect(message.length).toBeGreaterThan('Stored on this device'.length)
    expect(document.documentElement.lang).toBe(PSEUDO_LOCALE)
  })

  it('renders the empty state with every string transformed', () => {
    const { container } = render(<EmptyState query="" onClearSearch={() => {}} onAddPhotos={() => {}} />)
    expect(screen.getByRole('heading')).toHaveTextContent(/^\[.*\]$/)
    expect(untranslated(container)).toEqual([])
  })

  it('transforms the query echoed in the no-results message and keeps it intact', () => {
    const { container } = render(<EmptyState query="Lisbon" onClearSearch={() => {}} onAddPhotos={() => {}} />)
    expect(screen.getByText(/Lisbon/)).toBeInTheDocument()
    expect(untranslated(container, ['Lisbon'])).toEqual([])
  })

  it('transforms the selection bar, top bar and tab bar', () => {
    const { container: selection } = render(<SelectionBar count={2} onRemove={() => {}} onClear={() => {}} />)
    expect(untranslated(selection)).toEqual([])
    const { container: top } = render(
      <TopBar query="" inputRef={{ current: null }} searchRef={{ current: null }} onQueryChange={() => {}} onFiles={() => {}} />,
    )
    expect(untranslated(top)).toEqual([])
    const { container: tabs } = render(
      <MemoryRouter>
        <TabBar />
      </MemoryRouter>,
    )
    expect(untranslated(tabs)).toEqual([])
  })

  it('transforms the sidebar and the not-found screen', () => {
    const { container: side } = render(
      <MemoryRouter>
        <Sidebar photos={[photo('a')]} />
      </MemoryRouter>,
    )
    expect(untranslated(side)).toEqual([])
    const { container: missing } = render(
      <MemoryRouter>
        <NotFound />
      </MemoryRouter>,
    )
    expect(untranslated(missing)).toEqual([])
  })
})

describe('plurals (ICU)', () => {
  it('chooses the singular only for exactly one', () => {
    expect(i18n.t('library.photoCount', { count: 0 })).toBe('0 photos')
    expect(i18n.t('library.photoCount', { count: 1 })).toBe('1 photo')
    expect(i18n.t('library.photoCount', { count: 2 })).toBe('2 photos')
    expect(i18n.t('library.albumCount', { count: 1 })).toBe('1 album')
  })

  it('reads "N photos added, M skipped" with the right plural for each count', () => {
    const img = { id: 'x', name: 'x', url: 'data:,', createdAt: 0, favorite: false, album: 'Imports' }
    expect(summarize({ photos: [img], skipped: [] })).toBe('1 photo added')
    expect(summarize({ photos: [img, img], skipped: [{ name: 'a.txt', reason: 'not-image' }] })).toBe(
      '2 photos added, 1 skipped (not an image)',
    )
    expect(
      summarize({
        photos: [img],
        skipped: [
          { name: 'a.txt', reason: 'not-image' },
          { name: 'b.txt', reason: 'not-image' },
        ],
      }),
    ).toBe('1 photo added, 2 skipped (not images)')
    expect(summarize({ photos: [], skipped: [{ name: 'a', reason: 'unreadable' }] })).toBe(
      'No photos added, 1 skipped (could not be read)',
    )
  })

  it('pluralises under the pseudo-locale too, so plural messages stay valid there', async () => {
    await i18n.changeLanguage(PSEUDO_LOCALE)
    try {
      expect(i18n.t('library.photoCount', { count: 1 })).toMatch(/^\[.*1 .*~?\]$/)
      expect(i18n.t('library.photoCount', { count: 3 })).toMatch(/3/)
    } finally {
      await i18n.changeLanguage(DEFAULT_LOCALE)
    }
  })
})

describe('Intl helpers', () => {
  it('format dates in the active locale', () => {
    expect(activeLocale()).toBe(DEFAULT_LOCALE)
    const time = Date.UTC(2024, 0, 15, 12)
    expect(formatDate(time)).toBe(new Intl.DateTimeFormat(DEFAULT_LOCALE, { dateStyle: 'medium' }).format(time))
  })
})
