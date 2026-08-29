import { chromium } from 'playwright'

const base = 'http://127.0.0.1:3000'
const pages = ['/imports', '/reviews', '/questions', '/settings']

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })

let bad = 0
for (const path of pages) {
  const page = await ctx.newPage()
  const errors = []
  const failedApi = []
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(m.text().slice(0, 200))
  })
  page.on('response', (r) => {
    const u = r.url()
    if (u.includes('/api/v1/') && r.status() >= 400) failedApi.push(`${r.status()} ${u.replace(base, '')}`)
  })
  page.on('pageerror', (e) => errors.push(`pageerror: ${String(e).slice(0, 200)}`))

  await page.goto(base + path, { waitUntil: 'networkidle', timeout: 45000 })
  await page.waitForTimeout(1200)

  const shot = `/tmp/ma-${path.replace(/\//g, '') || 'root'}.png`
  await page.screenshot({ path: shot })

  // Is there real rendered text, not a blank frame?
  const text = (await page.locator('body').innerText()).replace(/\s+/g, ' ').trim()
  const h1 = await page.locator('h1, h2').first().innerText().catch(() => '(none)')

  console.log(`\n=== ${path} ===`)
  console.log(`heading: ${h1.slice(0, 80)}`)
  console.log(`text len: ${text.length}`)
  console.log(`preview: ${text.slice(0, 220)}`)
  console.log(`api failures: ${failedApi.length ? failedApi.join(', ') : 'none'}`)
  console.log(`console errors: ${errors.length ? errors.slice(0, 3).join(' | ') : 'none'}`)
  console.log(`screenshot: ${shot}`)
  if (text.length < 40 || failedApi.length) bad++
  await page.close()
}

await browser.close()
console.log(`\n== pages with problems: ${bad}/${pages.length} ==`)
