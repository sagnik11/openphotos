/**
 * What suggested tags are called, by the word's key (server/src/openphotos/ml/tag_words.json). A tag that is made from
 * a suggestion gets this name.
 */
import type { TFunction } from 'i18next'
import { addMessages } from './index'
import tagwords from './locales/en.tagwords.json'

addMessages(tagwords)

/** `name` is the server's, for a word that is newer than this page. */
export const wordName = (t: TFunction, word: string, name: string): string => t(`tagword.${word}` as 'tagword.sea', { defaultValue: name })
