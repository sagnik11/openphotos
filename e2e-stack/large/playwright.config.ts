import { defineConfig } from '@playwright/test'
import base from '../playwright.config'

// The very large upload (large-upload.spec.ts), on a fresh stack of its own:
//
//   python3 e2e-stack/stack.py up && npx playwright test -c e2e-stack/large

export default defineConfig({ ...base, testDir: '.', outputDir: '../test-results', reporter: [['list']] })
