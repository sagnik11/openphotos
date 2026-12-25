import i18next from 'i18next'
import ICU from 'i18next-icu'
import { initReactI18next } from 'react-i18next'
import en from './locales/en.json'
import type enAgents from './locales/en.agents.json'
import type enMl from './locales/en.ml.json'
import type enTags from './locales/en.tags.json'
import type enTagwords from './locales/en.tagwords.json'
import type enSearch from './locales/en.search.json'
import { pseudoLocalize } from './pseudo'

/**
 * Translations are bundled and initialised synchronously: no network fetch, so the CSP's
 * `connect-src 'self'` and the no-third-party check are unaffected by locale changes.
 * Messages use ICU syntax (plurals, select, number arguments), compiled by i18next-icu.
 */
export const DEFAULT_LOCALE = 'en'
/** Pseudo-locale for spotting hard-coded text. Available in development and tests only. */
export const PSEUDO_LOCALE = 'en-XA'
/** Dev-only setting that picks the pseudo-locale on every load (`?lng=en-XA` also works). */
export const LOCALE_STORAGE_KEY = 'openphotos.lng'

const pseudoAvailable = import.meta.env.DEV || import.meta.env.MODE === 'test'

// Typed keys: `t('nav.photos')` is checked against en.json (and its parts that load later) by `npm run typecheck`.
declare module 'i18next' {
  interface CustomTypeOptions {
    defaultNS: 'translation'
    resources: { translation: typeof en & typeof enMl & typeof enSearch & typeof enTags & typeof enTagwords & typeof enAgents }
  }
}

function requestedLocale(): string {
  if (!pseudoAvailable) return DEFAULT_LOCALE
  const fromUrl = new URLSearchParams(window.location.search).get('lng')
  const fromStorage = localStorage.getItem(LOCALE_STORAGE_KEY)
  return (fromUrl ?? fromStorage) === PSEUDO_LOCALE ? PSEUDO_LOCALE : DEFAULT_LOCALE
}

const resources: Record<string, { translation: object }> = { [DEFAULT_LOCALE]: { translation: en } }
if (pseudoAvailable) {
  resources[PSEUDO_LOCALE] = { translation: pseudoLocalize(en) }
}

i18next
  .use(ICU)
  .use(initReactI18next)
  .init({
    resources,
    lng: requestedLocale(),
    fallbackLng: DEFAULT_LOCALE,
    // Resources are inline, so init finishes before the first render and t() works straight away.
    initAsync: false,
    // React escapes output already; HTML-escaping here would double-escape names like "A & B".
    interpolation: { escapeValue: false },
  })

// Keep <html lang> in step so the browser and assistive technology know the language.
document.documentElement.lang = i18next.resolvedLanguage ?? DEFAULT_LOCALE
i18next.on('languageChanged', (lng) => {
  document.documentElement.lang = lng
})

/** Adds a part of the catalogue that loads with a screen of its own (`en.<part>.json`). */
export function addMessages(messages: Parameters<typeof pseudoLocalize>[0]) {
  i18next.addResourceBundle(DEFAULT_LOCALE, 'translation', messages, true)
  if (pseudoAvailable) i18next.addResourceBundle(PSEUDO_LOCALE, 'translation', pseudoLocalize(messages), true)
}

export { i18next as i18n }
export default i18next
