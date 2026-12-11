// Local operator browser check. Run with the one-time URL printed by `perfpilot studio`.
// node e2e/studio.check.mjs '<launch-url>' <screenshot-dir>
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const require = createRequire(import.meta.url)
const { chromium } = require(process.env.PLAYWRIGHT_PATH ?? '../../video/node_modules/playwright')
const url = process.argv[2]
const output = process.argv[3]
if (!url?.includes('#token=') || !output) throw new Error('Pass launch URL and screenshot directory')
mkdirSync(output, { recursive: true })
const browser = await chromium.launch()
const errors = []
let page
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } })
  page = await context.newPage()
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(url, { waitUntil: 'domcontentloaded' })
  await page.getByRole('heading', { name: 'New investigation' }).waitFor()
  if (await page.getByRole('link', { name: 'New investigation' }).count() !== 1) throw new Error('Studio navigation missing')
  if (await page.evaluate(() => location.hash)) throw new Error('Launch token stayed in the URL')
  await page.screenshot({ path: join(output, 'studio-ready.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error('Studio overflows mobile viewport')
  await page.screenshot({ path: join(output, 'studio-mobile.png'), fullPage: true })
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.getByRole('button', { name: 'Run scripted fixture' }).click()
  await page.getByRole('heading', { name: 'SCRIPTED fixture' }).waitFor()
  await page.getByRole('heading', { name: 'Activity' }).waitFor()
  await page.locator('.ws-row').first().waitFor({ timeout: 90000 })
  await page.screenshot({ path: join(output, 'studio-running.png'), fullPage: true })
  const cancel = page.getByRole('button', { name: 'Cancel job' })
  if (await cancel.isVisible()) await cancel.click()
  await page.getByText(/Status: (cancelled|lost|failed|refused|succeeded|inconclusive)/).waitFor({ timeout: 240000 })
  await page.screenshot({ path: join(output, 'studio-finished.png'), fullPage: true })
  const publicPage = await (await browser.newContext()).newPage()
  await publicPage.goto(url.split('#')[0].replace('/studio', '/'), { waitUntil: 'domcontentloaded' })
  if (await publicPage.getByRole('link', { name: 'New investigation' }).count()) throw new Error('Studio navigation visible without a session')
  if (errors.length) throw new Error(errors.join('\n'))
  console.log('Studio browser checks passed; screenshots:', output)
} finally {
  await browser.close()
}
