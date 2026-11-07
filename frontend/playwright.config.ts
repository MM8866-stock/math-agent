import { defineConfig, devices } from '@playwright/test'
import { requireControlledE2E } from './tests/e2e/control'

// Every entry, including `playwright test` without E2E flags, must authenticate
// while loading config: output cleanup and webServer run before globalSetup.
const grant = requireControlledE2E()
if (process.env.E2E_START_BACKEND !== '1') throw new Error('E2E_CONTROL: partial controlled mode is forbidden')
const shellQuote = (value: string) => "'" + value.replaceAll("'", "'\\''") + "'"

export default defineConfig({
  testDir: './tests/e2e',
  // The controlled frontend itself is an owned fresh temporary copy. Next's
  // .next, Playwright outputs and dotenv discovery never touch the host tree.
  outputDir: `${grant.root}/frontend/test-results`,
  // Do not retain Playwright's automatic DOM/error-context artifacts. The
  // separate private reporter keeps only bounded, allowlisted source metadata.
  preserveOutput: 'never',
  timeout: 30_000,
  expect: {
    timeout: 5_000,
  },
  fullyParallel: false,
  reporter: [['list'], ['./tests/e2e/failure-metadata-reporter.ts']],
  globalSetup: './tests/e2e/global-setup.ts',
  globalTeardown: './tests/e2e/global-teardown.ts',
  use: {
    baseURL: 'http://127.0.0.1:3000',
    trace: 'on-first-retry',
  },
  webServer: {
    // The owned source copy shares only read-only dependencies via an external
    // symlink. Turbopack rejects that root boundary; supported Webpack resolves it
    // without broadening the owned filesystem or loading the host application's env.
    command: `${shellQuote(grant.node)} node_modules/next/dist/bin/next dev --webpack --hostname 127.0.0.1 --port 3000`,
    url: 'http://127.0.0.1:3000',
    env: { BACKEND_INTERNAL_URL: 'http://127.0.0.1:8000' },
    reuseExistingServer: false,
    gracefulShutdown: { signal: 'SIGINT', timeout: 5_000 },
    timeout: 60_000,
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
    {
      name: 'mobile-chromium',
      use: { ...devices['Pixel 7'] },
    },
  ],
})
