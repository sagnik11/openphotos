import { defineConfig } from '@playwright/test'
import base from './playwright.config'

// The performance specs (e2e/*.perf.spec.ts): one browser at a time, nothing else running beside them.
export default defineConfig({
  ...base,
  testIgnore: [],
  testMatch: '**/*.perf.spec.ts',
  fullyParallel: false,
  workers: 1,
})
