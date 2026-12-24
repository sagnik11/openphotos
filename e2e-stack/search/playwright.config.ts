import { defineConfig } from '@playwright/test'
import base from '../playwright.config'

// Smart search and people with the real models (search-and-people.spec.ts), on a fresh stack of its own:
//
//   python3 e2e-stack/search/fetch_pictures.py
//   python3 e2e-stack/stack.py up --search-and-people && npx playwright test -c e2e-stack/search

export default defineConfig({ ...base, testDir: '.', outputDir: '../test-results', reporter: [['list'], ['html', { open: 'never', outputFolder: '../playwright-report' }]] })
