// Capture the replay workspace at a screen-share viewport. Usage:
//   node e2e/shoot.mjs <base-url> <out-dir> [run-id]
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
const require = createRequire(import.meta.url)
const { chromium } = require(process.env.PLAYWRIGHT_PATH ?? '../../video/node_modules/playwright')

const BASE = (process.argv[2] ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
const OUT = process.argv[3] ?? '/tmp/m18/m20'
const RUN = process.argv[4] ?? 'a37e969c8b0b45e09cc0274977a7bc9f'
mkdirSync(OUT, { recursive: true })
const browser = await chromium.launch()
const page = await (await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 })).newPage()
const errors = []
page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
page.on('pageerror', e => errors.push(String(e)))
await page.goto(`${BASE}/investigations/${RUN}/replay`, { waitUntil: 'networkidle' })
const cursor = async n => { while (true) { const t = await page.locator('.ws-clock').innerText(); if (Number(/(\d+) \/ 47/.exec(t)?.[1] ?? 0) >= n) return; await page.waitForTimeout(150) } }
const shot = async name => page.screenshot({ path: join(OUT, `${name}.png`) })
await page.getByRole('button', { name: 'Pause replay' }).click()
await shot('00-start')
await page.getByRole('button', { name: 'Restart replay' }).click()
await cursor(10); await page.getByRole('button', { name: 'Pause replay' }).click(); await shot('01-profile-search')
await page.getByRole('button', { name: 'Play replay' }).click()
await cursor(22); await page.getByRole('button', { name: 'Pause replay' }).click(); await shot('02-hypotheses')
await page.getByRole('button', { name: 'Play replay' }).click()
await cursor(31); await page.getByRole('button', { name: 'Pause replay' }).click(); await shot('03-denied-patch')
await page.getByRole('button', { name: 'Play replay' }).click()
await cursor(44); await page.getByRole('button', { name: 'Pause replay' }).click(); await shot('04-initial-verification')
await page.getByRole('button', { name: 'Play replay' }).click()
await cursor(47); await page.waitForTimeout(600); await shot('05-complete')
console.log('errors:', errors.length ? errors : 'none')
await browser.close()
