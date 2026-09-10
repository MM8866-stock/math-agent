import { defineConfig, devices } from '@playwright/test'

const shouldStartBackend = process.env.E2E_START_BACKEND === '1'

export default defineConfig({
  testDir: './tests/e2e',
  timeout: 30_000,
  expect: {
    timeout: 5_000,
  },
  fullyParallel: false,
  reporter: [['list']],
  globalSetup: shouldStartBackend ? './tests/e2e/global-setup.ts' : undefined,
  globalTeardown: shouldStartBackend ? './tests/e2e/global-teardown.ts' : undefined,
  use: {
    baseURL: 'http://localhost:3000',
    trace: 'on-first-retry',
  },
  webServer: {
    // Playwright must also work from a Git worktree where node_modules is a
    // shared symlink outside the worktree root. Turbopack rejects that layout;
    // webpack keeps this test-only dev server deterministic without changing
    // the production build command.
    command: 'npm run dev -- --webpack --port 3000',
    url: 'http://localhost:3000',
    env: shouldStartBackend
      ? { BACKEND_INTERNAL_URL: 'http://127.0.0.1:8000' }
      : undefined,
    reuseExistingServer: !shouldStartBackend,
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
