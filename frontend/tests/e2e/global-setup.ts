// This hook never owns resources, opens listeners, or starts backend processes.
// The Python owner must finish setup/API/worker readiness before launching us.
import { readBrowserAccounts } from './browser-auth-fixture'
import { requireControlledE2E } from './control'

export default async function globalSetup() {
  const context = requireControlledE2E()
  if (context.auth_bypass !== '0' || context.metadata) {
    throw new Error('E2E_CONTROL: only the non-bypassed owned auth slice is enabled')
  }
  // Require setup's run-bound exclusive private fixture; do not forward its
  // contents, or any backend token/connection materials, through public context.
  readBrowserAccounts(context)
}
