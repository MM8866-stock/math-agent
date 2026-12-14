// Application-level tests for the owned auth-only run. Every auth/API response
// comes from the actual Next proxy/backend; no route.fulfill or identity mocks.
// The delayed-response case withholds the real server's response start, never
// fabricates a response or relies on CDP pausing after Cookie processing.
import {
  devices, expect, test, type BrowserContext, type BrowserContextOptions, type Page,
} from '@playwright/test'

import { readBrowserAccounts, type BrowserAccount, type BrowserAccounts } from './browser-auth-fixture'
import { requireControlledE2E } from './control'
import { readLoginBarrier, releaseLoginBarrier, waitForLoginHeld } from './browser-auth-barrier-fixture'

const ORIGIN = 'http://127.0.0.1:3000'
let accounts: BrowserAccounts

// The controlled runner pins --project=chromium, so the mobile smoke applies the
// project's Pixel 7 descriptor by hand. defaultBrowserType only picks a launcher
// and is not a BrowserContext option; everything else (viewport, screen, UA,
// scale, touch) comes from the pinned descriptor. No trace/video/screenshots are
// requested and service workers stay blocked, matching the file-scoped use block.
function pixel7ContextOptions(): BrowserContextOptions {
  const { defaultBrowserType, ...emulation } = devices['Pixel 7']
  if (defaultBrowserType !== 'chromium') throw new Error('Pixel 7 emulation requires the pinned Chromium runner')
  return {
    ...emulation,
    baseURL: ORIGIN,
    serviceWorkers: 'block',
    // A fresh context is already empty; state this explicitly so no session can leak in.
    storageState: { cookies: [], origins: [] },
  }
}

async function submitCredentials(page: Page, account: BrowserAccount, wrongPassword = false) {
  await page.getByLabel('用户名', { exact: true }).fill(account.username)
  // Even an action failure must not place the random test password in a
  // reporter's locator call log. Traces/videos/screenshots are also disabled.
  try {
    await page.getByLabel('密码', { exact: true }).fill(wrongPassword ? 'not-a-real-password' : account.password)
  } catch {
    throw new Error('BROWSER_AUTH: credential field could not be filled')
  }
  await page.getByRole('button', { name: '登录', exact: true }).click()
}

async function login(page: Page, account: BrowserAccount) {
  await page.goto(`${ORIGIN}/login?returnTo=%2Fimports`)
  await expect(page.getByRole('button', { name: '登录', exact: true })).toBeEnabled()
  await submitCredentials(page, account)
  await expect(page).toHaveURL(`${ORIGIN}/imports`)
  await expect(page.getByRole('navigation', { name: '控制台主导航' })).toBeVisible()
}

async function sessionCookie(context: BrowserContext) {
  return (await context.cookies(`${ORIGIN}/api/v1/auth/me`)).find((cookie) => cookie.name === 'math_session')
}

// Artifact options are worker-scoped in pinned Playwright: configure at file
// scope, never inside describe. They stay disabled even for collection failures.
test.use({
  baseURL: ORIGIN,
  storageState: { cookies: [], origins: [] },
  trace: 'off', video: 'off', screenshot: 'off', serviceWorkers: 'block',
})

test.describe('owned browser authentication (Chromium desktop and emulated Pixel 7)', () => {
  // A retry must be a NEW owned round with fresh accounts; replaying this suite
  // against the same seeds can exhaust the real five-attempt login limit.
  test.describe.configure({ mode: 'serial', retries: 0 })
  test.skip(({ browserName, isMobile }) => browserName !== 'chromium' || isMobile,
    'Runs in the controlled Chromium desktop project; the mobile smoke emulates Pixel 7 in its own context')
  test.beforeAll(() => {
    accounts = readBrowserAccounts(requireControlledE2E())
  })

  test('anonymous gate, wrong credentials, real cookie persistence, CSRF and logout', async ({ page, context }) => {
    test.setTimeout(60_000)
    const denied = await context.request.get(`${ORIGIN}/api/v1/imports`)
    expect(denied.status()).toBe(401)
    await page.goto(`${ORIGIN}/imports`)
    await expect(page).toHaveURL(/\/login(?:\?|$)/)
    await expect(page.getByRole('navigation', { name: '控制台主导航' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '登录', exact: true })).toBeEnabled()

    await submitCredentials(page, accounts.admin, true)
    await expect(page.locator('form').getByRole('alert')).toHaveText('用户名或密码错误')
    await expect(page.getByRole('navigation', { name: '控制台主导航' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '登录', exact: true })).toBeEnabled()
    await submitCredentials(page, accounts.admin)
    await expect(page).toHaveURL(`${ORIGIN}/imports`)
    await expect(page.getByRole('link', { name: '系统设置', exact: true })).toBeVisible()

    const cookie = await sessionCookie(context)
    expect(Boolean(cookie)).toBe(true)
    expect(cookie?.httpOnly).toBe(true)
    expect(cookie?.sameSite).toBe('Lax')
    expect(cookie?.path).toBe('/api/v1')
    expect(cookie?.secure).toBe(false) // Explicitly approved loopback HTTP mode only.
    const remaining = (cookie?.expires ?? 0) - Date.now() / 1000
    expect(remaining > 2_591_800 && remaining <= 2_592_001).toBe(true)
    // Use an /api/v1 page path for cookie visibility, not merely '/' path scoping.
    const probe = await context.newPage()
    try {
      await probe.goto(`${ORIGIN}/api/v1/health`)
      expect(await probe.evaluate(() => !/(?:^|;\s*)math_(?:session|family)=/.test(document.cookie))).toBe(true)
    } finally { await probe.close() }
    await page.reload()
    await expect(page.getByRole('link', { name: '系统设置', exact: true })).toBeVisible()

    const forbidden = await page.evaluate(async () => (await fetch('/api/v1/auth/logout', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ request_id: crypto.randomUUID() }),
    })).status)
    expect(forbidden).toBe(403) // Real browser Origin, deliberately missing CSRF header.
    await page.reload()
    await expect(page.getByRole('link', { name: '系统设置', exact: true })).toBeVisible()
    const logoutResponse = page.waitForResponse((response) =>
      response.url() === `${ORIGIN}/api/v1/auth/logout` && response.request().method() === 'POST')
    await page.getByRole('button', { name: '退出登录', exact: true }).click()
    expect((await logoutResponse).status()).toBe(204)
    await expect(page).toHaveURL(/\/login(?:\?|$)/)
    // Logout deliberately keeps the HttpOnly token, but server revocation must
    // make the still-present cookie unusable on a later fresh navigation.
    expect(Boolean(await sessionCookie(context))).toBe(true)
    await page.goto(`${ORIGIN}/imports`)
    await expect(page).toHaveURL(/\/login(?:\?|$)/)
    expect((await context.request.get(`${ORIGIN}/api/v1/imports`)).status()).toBe(401)
  })

  test('ordinary user has real server 403 on an emulated Pixel 7 and another browser survives logout', async ({ page, browser }) => {
    test.setTimeout(60_000)
    await login(page, accounts.admin)
    const other = await browser.newContext(pixel7ContextOptions())
    try {
      const ordinary = await other.newPage()
      await login(ordinary, accounts.user)
      await expect(ordinary.getByRole('link', { name: '系统设置', exact: true })).toHaveCount(0)
      const status = await ordinary.evaluate(async () => (await fetch('/api/v1/settings/model-providers')).status)
      expect(status).toBe(403) // Actual require_admin dependency, not hidden navigation only.
      await expect(ordinary.getByRole('navigation', { name: '控制台主导航' })).toBeVisible()

      // Main mobile interaction: open the real dialog, switch the source away
      // from its actual default, then close it without selecting or uploading
      // any file and without calling an external service.
      const newImport = ordinary.getByRole('button', { name: '新建导入', exact: true })
      await expect(newImport).toBeEnabled()
      await newImport.click()
      const dialog = ordinary.getByRole('dialog', { name: '新建导入' })
      await expect(dialog).toBeVisible()
      const zjwSource = dialog.getByRole('button', { name: '组卷网链接', exact: true })
      const pdfSource = dialog.getByRole('button', { name: 'PDF 文件', exact: true })
      await expect(zjwSource).toHaveAttribute('aria-pressed', 'true')
      await pdfSource.click()
      await expect(pdfSource).toHaveAttribute('aria-pressed', 'true')
      await expect(zjwSource).toHaveAttribute('aria-pressed', 'false')
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
      await expect(dialog).toHaveCount(0)

      await page.getByRole('button', { name: '退出登录', exact: true }).click()
      await expect(page).toHaveURL(/\/login(?:\?|$)/)
      await ordinary.reload()
      await expect(ordinary.getByRole('navigation', { name: '控制台主导航' })).toBeVisible()
      await expect(ordinary.getByRole('link', { name: '系统设置', exact: true })).toHaveCount(0)
    } finally { await other.close() }
  })

  test('real delayed login Set-Cookie cannot restore a family after another tab logs out', async ({ page, context }) => {
    test.setTimeout(60_000)
    await login(page, accounts.admin)
    const oldCookie = (await sessionCookie(context))?.value
    const intent = await context.newPage()
    const barrier = readLoginBarrier(requireControlledE2E())
    let held = false
    let released = false
    try {
      await intent.goto(`${ORIGIN}/login?returnTo=%2Fimports`)
      await expect(intent.getByRole('button', { name: '登录', exact: true })).toBeEnabled()
      await intent.route(`${ORIGIN}/api/v1/auth/login`, async route => {
        // Header-only timing control on a real request; no route.fulfill and no
        // changed credentials, status, body, Cookie, or application identity.
        try {
          await route.continue({ headers: {
            ...route.request().headers(), 'x-e2e-hold-login-response': barrier.token,
          } })
        } catch { throw new Error('BROWSER_AUTH: real response timing control failed') }
      })
      const loginReply = intent.waitForResponse(reply =>
        reply.url() === `${ORIGIN}/api/v1/auth/login` && reply.request().method() === 'POST')
      void loginReply.catch(() => {})
      const submitting = submitCredentials(intent, accounts.user)
      void submitting.catch(() => {})
      await waitForLoginHeld(barrier)
      held = true
      // The real transaction committed and prepared a session response, but not
      // one response-start byte has been released to the browser yet.
      expect((await sessionCookie(context))?.value === oldCookie).toBe(true)

      const loggedOut = page.waitForResponse((reply) =>
        reply.url() === `${ORIGIN}/api/v1/auth/logout` && reply.request().method() === 'POST')
      // Programmatic DOM click intentionally avoids a focus-triggered /me race:
      // it exercises the real React logout handler in the still-open other tab.
      await page.getByRole('button', { name: '退出登录', exact: true }).evaluate((element: HTMLButtonElement) => element.click())
      expect((await loggedOut).status()).toBe(204)
      await expect(page).toHaveURL(/\/login(?:\?|$)/)
      releaseLoginBarrier(barrier)
      released = true
      expect((await loginReply).status()).toBe(200)
      await submitting
      await expect.poll(async () => {
        const cookie = await sessionCookie(context)
        return Boolean(cookie && cookie.value !== oldCookie)
      }).toBe(true) // Prove the late real Set-Cookie actually reached the browser.
      const unauthorized = intent.waitForResponse((reply) =>
        reply.url() === `${ORIGIN}/api/v1/auth/me` && reply.status() === 401)
      await intent.goto(`${ORIGIN}/imports`)
      await unauthorized
      await expect(intent).toHaveURL(/\/login(?:\?|$)/)
      await expect(intent.getByRole('navigation', { name: '控制台主导航' })).toHaveCount(0)
    } finally {
      if (held && !released) {
        try { releaseLoginBarrier(barrier) } catch { /* Owner's bound still applies. */ }
      }
      await intent.close()
    }
  })
})
