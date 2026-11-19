// The single owned browser_session_expiry case.
//
// One real administrator signs in through the rendered form; every request
// reaches the actual Next proxy and API. The owned API fixture shortens only
// this run's seeded administrator session row (and the matching login/me DTO)
// to a few seconds while the production Cookie Max-Age stays 12h. The test then
// waits passively for the application's own expiry check to receive a real 401:
// no reload, no focus/visibility script, no synthetic clock, no route.fulfill,
// no manual fetch as the trigger, and no cookie or credential copied, read or
// printed anywhere (trace/video/screenshot stay off).
import { expect, test, type BrowserContext } from '@playwright/test'

import { readBrowserAccounts } from './browser-auth-fixture'
import { requireControlledE2E } from './control'
import { ORIGIN, login } from './import-pipeline-helpers'

const CASE = 'browser_session_expiry'
const LOGIN = `${ORIGIN}/api/v1/auth/login`
const ME = `${ORIGIN}/api/v1/auth/me`
const IMPORTS = `${ORIGIN}/api/v1/imports`
// The owned fixture's shortened lifetime is a few seconds. Only a bounded, short
// value is accepted, so a missing fixture (12h production lifetime) cannot pass.
const SHORT_LIFETIME_MS = { min: 5_000, max: 25_000 }

// Worker-scoped artifact options belong at file scope, never inside describe.
test.use({
  baseURL: ORIGIN,
  storageState: { cookies: [], origins: [] },
  trace: 'off', video: 'off', screenshot: 'off', serviceWorkers: 'block',
})

async function sessionCookie(context: BrowserContext) {
  // Presence only: the token value is never read, compared or printed.
  return (await context.cookies(ME)).find((cookie) => cookie.name === 'math_session')
}

test.describe('owned browser session expiry (Chromium desktop)', () => {
  test.describe.configure({ mode: 'serial', retries: 0 })
  test.skip(({ browserName, isMobile }) => browserName !== 'chromium' || isMobile,
    'The owned session-expiry slice explicitly covers desktop Chromium only')

  test('server-side expiry returns the real browser to a safe login return path', async ({ page, context }) => {
    test.setTimeout(90_000)
    // The exact-case guard runs BEFORE the owned account file is read.
    const grant = requireControlledE2E()
    if (grant.fake_cases !== CASE || grant.metadata !== false || grant.auth_bypass !== '0') {
      throw new Error('BROWSER_SESSION_EXPIRY: controlled case changed')
    }
    const accounts = readBrowserAccounts(grant)

    // Count full document loads of the protected page: a reload in the wait
    // window would add a second one and could not be mistaken for the app's
    // own expiry check.
    const documents: string[] = []
    page.on('request', (request) => {
      if (request.resourceType() === 'document') documents.push(request.url())
    })

    const loginReply = page.waitForResponse((response) =>
      response.url() === LOGIN && response.request().method() === 'POST', { timeout: 30_000 })
    // A failing sign-in must not leave this pending wait as an unhandled rejection.
    void loginReply.catch(() => {})
    await login(page, accounts.admin)
    const loginResponse = await loginReply
    expect(loginResponse.status()).toBe(200)
    const issued = await loginResponse.json().catch(() => null) as { expires_at?: unknown } | null
    const issuedExpiry = typeof issued?.expires_at === 'string' ? Date.parse(issued.expires_at) : Number.NaN
    expect(Number.isFinite(issuedExpiry)).toBe(true)

    // The form navigates with router.replace, so the provider does not remount.
    // One real document load of the protected page is what produces the genuine
    // /me 200 whose server-provided expiry arms the application's own timer.
    const meReply = page.waitForResponse((response) =>
      response.url() === ME && response.status() === 200, { timeout: 30_000 })
    void meReply.catch(() => {})
    await page.goto(`${ORIGIN}/imports`)
    const me = await meReply
    expect(me.request().method()).toBe('GET')

    const session = await me.json().catch(() => null) as { expires_at?: unknown } | null
    const expiresAt = typeof session?.expires_at === 'string' ? Date.parse(session.expires_at) : Number.NaN
    expect(Number.isFinite(expiresAt)).toBe(true)
    // Boolean only: the real login reply and the real /me reply must describe the
    // same shortened server session, without printing either payload.
    expect(issuedExpiry === expiresAt).toBe(true)
    const remaining = expiresAt - Date.now()
    // Bounded short lifetime, not an exact constant: proves the owned fixture
    // shortened the real server row instead of the production 12h lifetime.
    expect(remaining).toBeGreaterThan(SHORT_LIFETIME_MS.min)
    expect(remaining).toBeLessThanOrEqual(SHORT_LIFETIME_MS.max)

    // Genuine authenticated protected UI before the session expires.
    await expect(page.getByRole('navigation', { name: '控制台主导航' })).toBeVisible()
    await expect(page.getByRole('link', { name: '系统设置', exact: true })).toBeVisible()
    expect(Boolean(await sessionCookie(context))).toBe(true)

    // Passive wait only: from here the test performs no navigation, reload,
    // focus/visibility dispatch, clock change or request of its own.
    const armedAt = Date.now()
    const expired = await page.waitForResponse((response) =>
      response.url() === ME && response.status() === 401, { timeout: 45_000 })
    const expiredAt = Date.now()

    expect(expired.request().method()).toBe('GET')
    // The 401 can only happen at or after the server-provided expiry, and it
    // takes real seconds from the arm point, so an immediate manual probe from
    // this test is excluded as the source.
    expect(expiredAt).toBeGreaterThanOrEqual(expiresAt - 250)
    expect(expiredAt - armedAt).toBeGreaterThanOrEqual(1_000)
    // The application re-checks on its own expiry timer, not the 30s interval.
    expect(expiredAt).toBeLessThan(expiresAt + 10_000)

    // The real React redirect keeps a same-origin relative return path.
    await expect(page).toHaveURL(/\/login\?returnTo=%2Fimports$/)
    const url = new URL(page.url())
    expect(url.origin).toBe(ORIGIN)
    expect(url.pathname).toBe('/login')
    expect([...url.searchParams.keys()]).toEqual(['returnTo'])
    expect(url.searchParams.get('returnTo')).toBe('/imports')

    // Protected controls are gone and the login form is functional again.
    await expect(page.getByRole('navigation', { name: '控制台主导航' })).toHaveCount(0)
    await expect(page.getByRole('link', { name: '系统设置', exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '退出登录', exact: true })).toHaveCount(0)
    await expect(page.getByRole('heading', { name: '登录 MathAgent' })).toBeVisible()
    await expect(page.getByRole('button', { name: '登录', exact: true })).toBeEnabled()

    // The browser kept its HttpOnly session cookie; only the server row expired,
    // so the real protected request is rejected by the server, not by a missing
    // cookie.
    expect(Boolean(await sessionCookie(context))).toBe(true)
    expect((await context.request.get(IMPORTS)).status()).toBe(401)

    // Exactly one full load of the protected page: no reload in the wait window.
    expect(documents.filter((document) => document === `${ORIGIN}/imports`)).toHaveLength(1)
  })
})
