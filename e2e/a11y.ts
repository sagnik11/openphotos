import AxeBuilder from '@axe-core/playwright'
import { expect, type Page } from '@playwright/test'

const SETTLE_MS = 5_000
const SCANS = 5

/**
 * Waits until no animation or transition is running: axe measures colours as they are painted, so text that is still
 * fading in has too little contrast. Endless animations are not waited for. Returns the page's count of animations and
 * transitions started so far (counted from the first call).
 */
function settled(page: Page) {
  return page.evaluate(async (limit) => {
    const w = window as Window & { __motionStarts?: number }
    if (w.__motionStarts === undefined) {
      w.__motionStarts = 0
      for (const type of ['animationstart', 'transitionrun']) document.addEventListener(type, () => w.__motionStarts!++, true)
    }
    const running = () => document.getAnimations().filter((a) => a.playState === 'running' && Number.isFinite(a.effect?.getComputedTiming().endTime))
    const deadline = performance.now() + limit
    while (running().length) {
      if (performance.now() > deadline) throw new Error(`Still animating after ${limit} ms: ${running().map((a) => (a.effect as KeyframeEffect).target?.className).join(', ')}`)
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    return w.__motionStarts
  }, SETTLE_MS)
}

/**
 * Fails when axe-core reports any serious or critical violation on the page, once it stands still. A scan during which
 * something began to move (a toast that arrives with the server's answer) is made again, at most five times in all.
 */
export async function expectNoSeriousViolations(page: Page) {
  let before = await settled(page)
  for (let scan = 1; ; scan++) {
    const { violations } = await new AxeBuilder({ page }).analyze()
    const after = await settled(page)
    if (after !== before && scan < SCANS) {
      before = after
      continue
    }
    const serious = violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
    const found = serious.map((v) => `${v.id} (${v.impact}): ${v.nodes.length} node(s), ${v.nodes.map((n) => n.target.join(' ')).join('; ')}`)
    expect(found).toEqual([])
    return
  }
}
