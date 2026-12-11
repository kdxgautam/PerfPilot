// Real-browser checks of the recorded-replay workspace. Reads only; starts no execution.
//   node e2e/replay.check.mjs <base-url> [screenshot-dir]
// Playwright is resolved from the (git-ignored) video project's node_modules.
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
const require = createRequire(import.meta.url)
const { chromium } = require(process.env.PLAYWRIGHT_PATH ?? '../../video/node_modules/playwright')

const BASE = (process.argv[2] ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
const SHOTS = process.argv[3]
const RUN = 'a37e969c8b0b45e09cc0274977a7bc9f'
const results = []
const check = (name, ok, extra = '') => { results.push([name, !!ok]); if (!ok) console.log('FAIL', name, extra) }
if (SHOTS) mkdirSync(SHOTS, { recursive: true })

const browser = await chromium.launch()
const errors = []
const open = async (width, height) => {
  const page = await (await browser.newContext({ viewport: { width, height } })).newPage()
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
  page.on('pageerror', e => errors.push(String(e)))
  return page
}
const count = async page => Number(/(\d+) \/ 47/.exec(await page.getByLabel('Replay clocks').innerText())?.[1] ?? -1)
const body = page => page.evaluate(() => document.body.innerText)
const shot = async (page, name) => { if (SHOTS) await page.screenshot({ path: join(SHOTS, `${name}.png`) }) }
const waitFor = async (page, n, ms = 90000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await count(page) >= n) return true; await page.waitForTimeout(100) } return false }

// 1. The featured result offers the replay.
let page = await open(1920, 1080)
await page.goto(BASE + '/', { waitUntil: 'networkidle' })
const watch = page.getByRole('link', { name: 'Watch investigation' }).first()
check('overview: Watch investigation on the featured result', await watch.isVisible())
await shot(page, 'overview-watch')
await watch.click()
await page.waitForURL(`**/investigations/${RUN}/replay`)
await page.getByLabel('Replay clocks').waitFor()
check('replay: persistent RECORDED REPLAY label', (await body(page)).includes('RECORDED REPLAY'))
check('replay: Superlinked generation and retrieval are visible', /Superlinked SIE Serverless/.test(await body(page)) && /Superlinked SIE/.test(await body(page)))
check('replay: nothing revealed that has not happened yet', !/2\.106|2\.160|0\.06941/.test(await body(page)))

// 2. Natural playback at demo pace, measured on the wall clock.
const started = Date.now()
await page.getByRole('button', { name: 'Restart replay' }).click()
check('replay: reaches the end', await waitFor(page, 47))
const wall = (Date.now() - started) / 1000
check(`replay: demo pace takes about a minute (${wall.toFixed(1)} s)`, wall > 52 && wall < 72)
const finished = await body(page)
check('replay: final verdict and cost appear at the end', /Independently verified · 2\.106×/.test(finished) && finished.includes('Host verdict (authoritative)'))
await shot(page, 'replay-complete')

// 3. Pause, step, stage navigation, speed, restart.
await page.getByRole('button', { name: 'Restart replay' }).click()
await waitFor(page, 5)
await page.getByRole('button', { name: 'Pause replay' }).click()
const paused = await count(page)
await page.waitForTimeout(1500)
check('controls: pause holds the replay still', (await count(page)) === paused)
await page.getByRole('button', { name: 'Next event' }).click()
check('controls: next event reveals exactly one event', (await count(page)) === paused + 1)
await page.getByRole('button', { name: /Independent confirmation/ }).click()
const atConfirm = await count(page)
check('stage navigation: seeks to the first recorded event of a stage', atConfirm === 45, String(atConfirm))
let text = await body(page)
check('stage navigation: earlier results are shown, later ones are not', text.includes('2.160') && !text.includes('2.106'))
await page.getByRole('button', { name: 'Next event' }).click()
check('controls: the confirmation appears with its own event', (await body(page)).includes('2.106'))
await page.getByRole('button', { name: 'Recorded 4×' }).click()
check('controls: speed selection is reflected', (await page.getByRole('button', { name: 'Recorded 4×' }).getAttribute('aria-pressed')) === 'true')
await page.getByRole('button', { name: 'Demo pace' }).click()
await page.evaluate(() => document.activeElement?.blur())
await page.keyboard.press('Space')
check('keyboard: space resumes playback', (await page.getByRole('button', { name: 'Pause replay' }).count()) === 1)
await page.keyboard.press('Space')
await page.getByRole('button', { name: 'Restart replay' }).click()
await page.getByRole('button', { name: 'Pause replay' }).click()
text = await body(page)
check('restart: clears results again', !/2\.106|2\.160/.test(text))
await page.getByRole('button', { name: 'Skip to the end' }).click()
await page.getByRole('tab', { name: 'Cost' }).click()
check('accounting: recorded cost after completion', (await body(page)).includes('$0.06941'))
await page.getByRole('tab', { name: 'Patches' }).click()
text = await body(page)
check('patches: both candidates and the actual rejection reason', text.includes('Malformed patch hunk') && text.includes('Patch 2') && /Format validated/.test(text))
await page.getByRole('tab', { name: 'Verification' }).click()
text = await body(page)
check('verification: initial and independent confirmation', text.includes('Initial verification') && text.includes('Independent confirmation from a fresh baseline'))
await page.getByRole('tab', { name: 'SIE search' }).click()
check('retrieval: Superlinked hits with ranks', /rerank #1/.test(await body(page)))
await page.getByRole('tab', { name: 'Hypotheses' }).click()
text = await body(page)
check('hypotheses: advisory reviews labeled', text.includes('advisory') && text.includes('H1') && text.includes('root cause'))
await page.getByRole('tab', { name: 'Profile' }).click()
check('profile: hottest function', (await body(page)).includes('_getitem_RepMatrix'))
const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
check('layout: no horizontal overflow at 1920x1080', overflow <= 1)
await shot(page, 'replay-end-profile')
await page.getByRole('link', { name: 'Open the completed-run view' }).click()
await page.waitForURL(`**/investigations/${RUN}`)
check('completed-run view is separate and still works', (await body(page)).includes('2.106'))
await page.getByRole('link', { name: 'Watch investigation' }).waitFor()
check('completed-run view offers the replay', (await page.getByRole('link', { name: 'Watch investigation' }).count()) === 1)
await page.context().close()

// 4. Layout at other widths, and bad ids.
for (const [w, h] of [[1280, 800], [768, 900], [390, 844]]) {
  page = await open(w, h)
  await page.goto(`${BASE}/investigations/${RUN}/replay`, { waitUntil: 'networkidle' })
  await page.getByRole('button', { name: 'Pause replay' }).click()
  await page.getByRole('button', { name: 'Skip to the end' }).click()
  const o = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  check(`layout: no horizontal overflow at ${w}px`, o <= 1, String(o))
  await shot(page, `replay-${w}`)
  await page.context().close()
}
page = await open(1920, 1080)
await page.goto(`${BASE}/investigations/${'f'.repeat(32)}/replay`, { waitUntil: 'networkidle' })
check('error state: unknown run is explained', (await body(page)).includes('Evidence was not found'))
await page.context().close()
check('no console errors', errors.filter(e => !/404|Failed to load resource/.test(e)).length === 0, errors.join(' | '))
await browser.close()
const failed = results.filter(([, ok]) => !ok)
console.log(`${results.length} checks, ${failed.length} failures`)
process.exit(failed.length ? 1 : 0)
