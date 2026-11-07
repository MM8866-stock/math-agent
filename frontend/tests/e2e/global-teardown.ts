// Python owns backend children, revocation, exact-ID resource cleanup and the
// durable lease. Playwright owns its configured Next webServer child only.
// A frontend capability must never terminate arbitrary globals/PIDs or infer
// that ownership can be released from a best-effort frontend callback.
export default async function globalTeardown() {
  return
}
