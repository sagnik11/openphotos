import AxeBuilder from '@axe-core/playwright'
import { expect, type Page } from '@playwright/test'

/** Fails when axe-core reports any serious or critical violation on the page. */
export async function expectNoSeriousViolations(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze()
  const serious = violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
  const found = serious.map((v) => `${v.id} (${v.impact}): ${v.nodes.length} node(s), ${v.nodes.map((n) => n.target.join(' ')).join('; ')}`)
  expect(found).toEqual([])
}
