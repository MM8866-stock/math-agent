// Backend lifecycle belongs to the Python owner, never to a frontend capability.
import { requireControlledE2E } from './control'

export default async function globalSetup() {
  requireControlledE2E()
  // U3c must provide owner-spawned setup/API/worker and their teardown contract.
  // Refuse BEFORE fake-model listen, subprocess spawn or database setup. Do not
  // revive the former shared-token path or forward backend secrets through TS.
  throw new Error('E2E_CONTROL: Python-owned backend lifecycle is not wired; frontend setup is closed')
}
