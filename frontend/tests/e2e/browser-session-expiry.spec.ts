// The owned browser_session_expiry case.
//
// The first test is the passive slice: one real administrator signs in through
// the rendered form; every request reaches the actual Next proxy and API. The
// owned API fixture shortens only this run's seeded administrator session row
// (and the matching login/me DTO) to a few seconds while the production Cookie
// Max-Age stays 12h. The test then waits passively for the application's own
// expiry check to receive a real 401: no reload, no focus/visibility script, no
// synthetic clock, no route.fulfill, no manual fetch as the trigger, and no
// cookie or credential copied, read or printed anywhere (trace/video/screenshot
// stay off).
//
// The second test adds the overlapping business-401 slice: two real settings
// GETs from the rendered settings page are paused, released after the same
// server-provided expiry, and both must come back as real 401s before the
// single login document commits.
import { expect, test, type BrowserContext, type Request, type Route } from '@playwright/test'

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

// The two real business GETs the rendered /settings/models page issues for an
// administrator. Both are held in the browser, never rewritten.
const SETTINGS_PATHS = [
  '/api/v1/settings/model-providers',
  '/api/v1/settings/model-bindings',
] as const
const SETTINGS_PATH_SET = new Set<string>(SETTINGS_PATHS)
const SETTINGS_RETURN_PATH = '/settings/models'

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

type Deferred = { promise: Promise<void>; resolve: () => void }

function deferred(): Deferred {
  let resolve!: () => void
  const promise = new Promise<void>((res) => { resolve = res })
  return { promise, resolve }
}

// Every wait in the overlapping-401 slice is bounded: a stuck route or a
// missing navigation must fail the test instead of hanging until the runner
// kills it.
async function withTimeout<T>(promise: Promise<T>, timeoutMs: number, message: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), timeoutMs)
  })
  try {
    return await Promise.race([promise, timeout])
  } finally {
    if (timer !== undefined) clearTimeout(timer)
  }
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

test.describe('owned browser overlapping business 401s (Chromium desktop)', () => {
  test.describe.configure({ mode: 'serial', retries: 0 })
  test.skip(({ browserName, isMobile }) => browserName !== 'chromium' || isMobile,
    'The owned overlapping-401 slice explicitly covers desktop Chromium only')

  test('two real business 401s settle on one safe login return path', async ({ page }) => {
    test.setTimeout(90_000)
    // The exact-case guard runs BEFORE the owned account file is read. This is
    // a fresh browser context, so the login below gets its own installation and
    // session family, and the owned fixture shortens only that new server row.
    const grant = requireControlledE2E()
    if (grant.fake_cases !== CASE || grant.metadata !== false || grant.auth_bypass !== '0') {
      throw new Error('BROWSER_SESSION_EXPIRY: controlled case changed')
    }
    const accounts = readBrowserAccounts(grant)

    const dialogs: string[] = []
    page.on('dialog', (dialog) => {
      dialogs.push(dialog.type())
      void dialog.dismiss().catch(() => {})
    })

    // Browser-level observations only: which real settings GETs were held, which
    // of them came back 401, and which login document the app asked for.
    const heldSettings = new Map<string, Request>()
    const settings401 = new Set<string>()
    const loginDocuments: string[] = []

    const settingsHeld = deferred()
    const settingsExpired = deferred()
    const meHeld = deferred()
    const loginDocumentHeld = deferred()

    const settingsGate = deferred()
    const meGate = deferred()
    const loginDocumentGate = deferred()

    const pending: Promise<void>[] = []

    // Set from the real login DTO below; the /me handler uses it to let an early
    // focus/visibility re-check pass through and hold only the app's own expiry
    // check at or after the server-provided expiry.
    let issuedExpiry = Number.NaN

    const settingsRoute = (url: URL) =>
      url.origin === ORIGIN && SETTINGS_PATH_SET.has(url.pathname)
    const meRoute = (url: URL) => url.origin === ORIGIN && url.pathname === '/api/v1/auth/me'
    const loginDocumentRoute = (url: URL) => url.origin === ORIGIN && url.pathname === '/login'

    const settingsHandler = async (route: Route) => {
      const request = route.request()
      const url = new URL(request.url())
      if (request.method() !== 'GET' || !settingsRoute(url)) {
        await route.continue().catch(() => {})
        return
      }
      if (!heldSettings.has(url.pathname)) heldSettings.set(url.pathname, request)
      if (heldSettings.size === SETTINGS_PATH_SET.size) settingsHeld.resolve()
      // Release the original request unchanged; the real backend decides that
      // the shortened session row has expired.
      const done = settingsGate.promise.then(() => route.continue()).catch(() => {})
      pending.push(done)
      await done
    }

    const meHandler = async (route: Route) => {
      const request = route.request()
      const url = new URL(request.url())
      if (request.method() !== 'GET' || !meRoute(url)
          || !Number.isFinite(issuedExpiry) || Date.now() < issuedExpiry - 250) {
        await route.continue().catch(() => {})
        return
      }
      meHeld.resolve()
      const done = meGate.promise.then(() => route.continue()).catch(() => {})
      pending.push(done)
      await done
    }

    const loginDocumentHandler = async (route: Route) => {
      const request = route.request()
      const url = new URL(request.url())
      if (request.resourceType() !== 'document' || !loginDocumentRoute(url)) {
        await route.continue().catch(() => {})
        return
      }
      loginDocuments.push(request.url())
      loginDocumentHeld.resolve()
      const done = loginDocumentGate.promise.then(() => route.continue()).catch(() => {})
      pending.push(done)
      await done
    }

    page.on('response', (response) => {
      const url = new URL(response.url())
      if (url.origin === ORIGIN && response.status() === 401
          && heldSettings.get(url.pathname) === response.request()) {
        settings401.add(url.pathname)
        if (settings401.size === SETTINGS_PATH_SET.size) settingsExpired.resolve()
      }
    })

    let settingsRouted = false
    let meRouted = false
    let loginDocumentRouted = false

    try {
      const loginReply = page.waitForResponse((response) =>
        response.url() === LOGIN && response.request().method() === 'POST', { timeout: 30_000 })
      void loginReply.catch(() => {})
      await login(page, accounts.admin)
      const loginResponse = await loginReply
      expect(loginResponse.status()).toBe(200)
      const issued = await loginResponse.json().catch(() => null) as { expires_at?: unknown } | null
      issuedExpiry = typeof issued?.expires_at === 'string'
        ? Date.parse(issued.expires_at)
        : Number.NaN
      expect(Number.isFinite(issuedExpiry)).toBe(true)
      const remaining = issuedExpiry - Date.now()
      expect(remaining).toBeGreaterThan(SHORT_LIFETIME_MS.min)
      expect(remaining).toBeLessThanOrEqual(SHORT_LIFETIME_MS.max)

      // Hold the two real settings GETs from the rendered page before the app's
      // expiry timer can run.
      await page.route(settingsRoute, settingsHandler)
      settingsRouted = true

      // Reach /settings/models only through the rendered client navigation.
      await page.getByRole('link', { name: '系统设置', exact: true }).click()
      await expect(page).toHaveURL(/\/settings$/, { timeout: 15_000 })
      await expect(page.getByRole('heading', { name: '系统设置', exact: true }))
        .toBeVisible({ timeout: 15_000 })
      await page.getByRole('link', { name: '模型服务', exact: true }).click()
      await expect(page).toHaveURL(/\/settings\/models$/, { timeout: 15_000 })
      await expect(page.getByRole('region', { name: '正在加载模型服务' }))
        .toBeVisible({ timeout: 15_000 })

      await withTimeout(settingsHeld.promise, 10_000,
        'BROWSER_SESSION_EXPIRY: the two real settings GETs were not both in flight')
      const heldAt = Date.now()
      expect(heldSettings.size).toBe(SETTINGS_PATH_SET.size)
      expect([...heldSettings.keys()].sort()).toEqual([...SETTINGS_PATHS].sort())
      // Both were already in flight before the server-provided expiry, while
      // the real settings UI was still waiting for them.
      expect(heldAt).toBeLessThan(issuedExpiry)
      await expect(page.getByRole('region', { name: '正在加载模型服务' })).toBeVisible()

      // Arm the expiry /me and login-document holds only after the two business
      // requests are proven in flight. The login page's earlier /me has already
      // completed; the expiry timer is the only /me expected from here.
      await page.route(meRoute, meHandler)
      meRouted = true
      await page.route(loginDocumentRoute, loginDocumentHandler)
      loginDocumentRouted = true

      await withTimeout(meHeld.promise, 30_000,
        'BROWSER_SESSION_EXPIRY: the application did not issue its own /me expiry check')
      const meHeldAt = Date.now()
      expect(meHeldAt).toBeGreaterThanOrEqual(issuedExpiry - 250)
      expect(meHeldAt).toBeGreaterThan(heldAt)

      const releasedAt = Date.now()
      expect(releasedAt).toBeGreaterThanOrEqual(issuedExpiry - 250)
      // Release the original requests unchanged. The backend, not this test,
      // decides that the shortened session row has expired.
      settingsGate.resolve()

      await withTimeout(settingsExpired.promise, 15_000,
        'BROWSER_SESSION_EXPIRY: both held settings GETs did not receive a real 401')
      expect([...settings401].sort()).toEqual([...SETTINGS_PATHS].sort())

      // The first real 401 starts the app's single navigation; the login
      // document is held so the old document can still receive the second 401.
      await withTimeout(loginDocumentHeld.promise, 15_000,
        'BROWSER_SESSION_EXPIRY: no login document navigation was observed after the business 401s')
      expect(loginDocuments).toHaveLength(1)
      const loginDocumentUrl = loginDocuments[0]
      if (loginDocumentUrl === undefined) {
        throw new Error('BROWSER_SESSION_EXPIRY: no held login document URL')
      }
      const loginUrl = new URL(loginDocumentUrl)
      expect(loginUrl.origin).toBe(ORIGIN)
      expect(loginUrl.pathname).toBe('/login')
      expect([...loginUrl.searchParams.keys()]).toEqual(['returnTo'])
      expect(loginUrl.searchParams.get('returnTo')).toBe(SETTINGS_RETURN_PATH)

      // Release the paused /me check and let the held login document commit.
      // Chromium may cancel the old document's /me; this slice does not claim
      // that request completed or count internal invalidation callbacks.
      meGate.resolve()
      loginDocumentGate.resolve()

      await expect(page).toHaveURL(/\/login\?returnTo=%2Fsettings%2Fmodels$/, { timeout: 15_000 })
      const finalUrl = new URL(page.url())
      expect(finalUrl.origin).toBe(ORIGIN)
      expect(finalUrl.pathname).toBe('/login')
      expect([...finalUrl.searchParams.keys()]).toEqual(['returnTo'])
      expect(finalUrl.searchParams.get('returnTo')).toBe(SETTINGS_RETURN_PATH)

      // The protected UI is gone, the login form works, and no dialog appeared.
      await expect(page.getByRole('navigation', { name: '控制台主导航' })).toHaveCount(0)
      await expect(page.getByRole('link', { name: '系统设置', exact: true })).toHaveCount(0)
      await expect(page.getByRole('button', { name: '退出登录', exact: true })).toHaveCount(0)
      await expect(page.getByRole('heading', { name: '登录 MathAgent' }))
        .toBeVisible({ timeout: 15_000 })
      await expect(page.getByRole('button', { name: '登录', exact: true }))
        .toBeEnabled({ timeout: 15_000 })
      expect(loginDocuments).toHaveLength(1)
      expect(dialogs).toEqual([])
    } finally {
      // Fail-safe release: never leave a route handler waiting on a gate.
      settingsGate.resolve()
      meGate.resolve()
      loginDocumentGate.resolve()
      if (settingsRouted) await page.unroute(settingsRoute, settingsHandler).catch(() => {})
      if (meRouted) await page.unroute(meRoute, meHandler).catch(() => {})
      if (loginDocumentRouted) {
        await page.unroute(loginDocumentRoute, loginDocumentHandler).catch(() => {})
      }
      await withTimeout(Promise.allSettled(pending), 5_000,
        'BROWSER_SESSION_EXPIRY: cleanup timed out').catch(() => {})
    }
  })
})
