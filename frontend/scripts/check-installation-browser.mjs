/**
 * Real Chromium + IndexedDB checks for the installation primitive only.
 * No app, backend, Docker, existing Playwright config or real HTTP listener.
 * Every context request is fulfilled/aborted in-process. No identifier is logged.
 * This is NOT browser login, Cookie, session, or backend authorization acceptance.
 */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/auth/installation.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
}).outputText
const script = `${compiled}\nwindow.getBrowserInstallation = getBrowserInstallation;`
const fixture = 'http://127.0.0.1:43191/installation-fixture'
const canonical = /^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/
const completed = []
let intercepted = 0
let unexpected = 0
const browser = await chromium.launch({ headless: true })
const watchdog = setTimeout(() => { void browser.close() }, 60_000)
watchdog.unref()

async function context() {
  const instance = await browser.newContext({ serviceWorkers: 'block' })
  await instance.route('**/*', async (route) => {
    intercepted++
    if (route.request().url() === fixture && route.request().method() === 'GET') {
      await route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><title>IndexedDB fixture</title>' })
    } else {
      unexpected++
      await route.abort()
    }
  })
  return instance
}

async function page(instance) {
  const tab = await instance.newPage()
  await tab.goto(fixture)
  await tab.addScriptTag({ type: 'module', content: script })
  return tab
}

async function readStored(tab) {
  return tab.evaluate(() => new Promise((resolve, reject) => {
    const open = indexedDB.open('mathagent-browser-installation', 1)
    open.onerror = () => reject(new Error('fixture database open failed'))
    open.onsuccess = () => {
      const db = open.result
      const transaction = db.transaction('installation', 'readonly')
      const request = transaction.objectStore('installation').get('id')
      transaction.oncomplete = () => { db.close(); resolve(request.result) }
      transaction.onabort = () => { db.close(); reject(new Error('fixture read aborted')) }
    }
  }))
}

async function replaceStored(tab, value) {
  await tab.evaluate((replacement) => new Promise((resolve, reject) => {
    const open = indexedDB.open('mathagent-browser-installation', 1)
    open.onupgradeneeded = () => open.result.createObjectStore('installation')
    open.onerror = () => reject(new Error('fixture database open failed'))
    open.onsuccess = () => {
      const db = open.result
      const transaction = db.transaction('installation', 'readwrite')
      transaction.objectStore('installation').put(replacement, 'id')
      transaction.oncomplete = () => { db.close(); resolve() }
      transaction.onabort = () => { db.close(); reject(new Error('fixture write aborted')) }
    }
  }), value)
}

try {
  const shared = await context()
  const tabs = await Promise.all(Array.from({ length: 8 }, () => page(shared)))
  assert.equal(await tabs[0].evaluate(() => isSecureContext && !!crypto.getRandomValues), true)
  completed.push('loopback-fixture-has-real-browser-secure-context-and-csprng')

  const identifiers = await Promise.all(tabs.map((tab) => tab.evaluate(() => window.getBrowserInstallation())))
  assert.equal(identifiers.every((identifier) => canonical.test(identifier)), true, 'identifier must be canonical')
  assert.equal(new Set(identifiers).size, 1, 'first initialization must be atomic across tabs')
  assert.equal((await readStored(tabs[0])) === identifiers[0], true, 'identifier must be committed before resolution')
  completed.push('eight-tabs-first-open-return-one-committed-canonical-installation')

  await tabs[0].reload()
  await tabs[0].addScriptTag({ type: 'module', content: script })
  assert.equal((await tabs[0].evaluate(() => window.getBrowserInstallation())) === identifiers[0], true, 'reload changed installation')
  completed.push('same-browser-context-reload-preserves-installation')

  const separate = await context()
  const other = await page(separate)
  const independent = await other.evaluate(() => window.getBrowserInstallation())
  assert.equal(canonical.test(independent), true)
  assert.equal(independent !== identifiers[0], true, 'independent browser contexts shared installation')
  await separate.close()
  completed.push('independent-browser-context-has-independent-installation')

  for (const invalid of ['bad-existing-value', '', null, 19]) {
    await replaceStored(tabs[1], invalid)
    const rejected = await tabs[1].evaluate(async () => {
      try { await window.getBrowserInstallation(); return false } catch { return true }
    })
    assert.equal(rejected, true, 'corrupt installation must fail closed')
    assert.equal(Object.is(await readStored(tabs[1]), invalid), true, 'corrupt installation was silently replaced')
  }
  completed.push('four-corrupt-stored-values-reject-without-rebuilding-identity')
  await shared.close()

  const aborted = await context()
  const interrupted = await page(aborted)
  const interruption = await interrupted.evaluate(async () => {
    const nativePut = IDBObjectStore.prototype.put
    IDBObjectStore.prototype.put = function (...args) {
      const request = nativePut.apply(this, args)
      this.transaction.abort()
      return request
    }
    try {
      try { await window.getBrowserInstallation(); return { rejected: false } }
      catch { return { rejected: true } }
    } finally { IDBObjectStore.prototype.put = nativePut }
  })
  assert.equal(interruption.rejected, true, 'aborted transaction exposed an identity')
  assert.equal((await readStored(interrupted)) === undefined, true, 'aborted transaction persisted installation')
  assert.equal(canonical.test(await interrupted.evaluate(() => window.getBrowserInstallation())), true)
  completed.push('real-idb-abort-rejects-does-not-persist-and-later-clean-transaction-can-succeed')
  await aborted.close()

  const unavailable = await context()
  const denied = await page(unavailable)
  const storageDenied = await denied.evaluate(async () => {
    Object.defineProperty(window, 'indexedDB', { configurable: true, value: undefined })
    try { await window.getBrowserInstallation(); return false } catch { return true }
  })
  assert.equal(storageDenied, true, 'unavailable browser storage must fail closed')
  await unavailable.close()
  completed.push('storage-unavailable-fails-closed')

  assert.equal(unexpected, 0, 'unexpected browser request was aborted')
  console.log(JSON.stringify({
    status: 'passed', browser: 'chromium', scenarios: completed, scenario_count: completed.length,
    fixture_requests_intercepted: intercepted, unexpected_requests_aborted: unexpected,
    real_http_listener: false, app_or_backend_started: false,
    not_covered: ['login', 'cookies', 'family/logout races', 'Next proxy', 'backend authorization', 'other browser engines'],
  }, null, 2))
} finally {
  clearTimeout(watchdog)
  await browser.close()
}
