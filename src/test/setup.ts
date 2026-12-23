import '@testing-library/jest-dom/vitest'
import { cleanup, configure } from '@testing-library/react'
import { afterEach, beforeEach, vi } from 'vitest'
// Initialises i18next (English) before any test renders; tests that need the pseudo-locale switch to it.
import '../i18n'
import { picturesShown } from '../grid/firstPictures'

// jsdom has HTMLDialogElement but not showModal()/close(); emulate the open state and close event.
if (typeof HTMLDialogElement !== 'undefined' && !HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function showModal() {
    this.setAttribute('open', '')
    // Browsers move focus to the first focusable descendant (the "dialog focusing steps").
    this.querySelector<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')?.focus()
  }
  HTMLDialogElement.prototype.close = function close() {
    if (!this.hasAttribute('open')) return
    this.removeAttribute('open')
    this.dispatchEvent(new Event('close'))
  }
}

// The auth screens are lazy chunks; give async queries room when the machine is busy.
configure({ asyncUtilTimeout: 5000 })

// The browser-only library unless a test brings a server (`mockServer`): the app then knows at once that there is none.
beforeEach(() => {
  picturesShown() // jsdom loads no pictures to wait for
  vi.stubEnv('VITE_OPENPHOTOS_UPLOADS', 'off')
})

afterEach(() => {
  cleanup()
  localStorage.clear()
})
