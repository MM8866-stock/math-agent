// Purpose-scoped handshake before Playwright cleanup/plugins. Never backend data.
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

export type E2EGrant = {
  protocol: 2; run_id: string; active: true; authorized_action: 'frontend-context'
  repo: string; root: string; storage: string; queue: string; auth_bypass: '0' | '1'
  metadata: boolean; fake_url: string; fake_port: number; fake_cases: string; python: string; node: string
}

const CONTEXT_KEYS = [
  'protocol', 'run_id', 'active', 'authorized_action', 'repo', 'root', 'storage', 'queue',
  'auth_bypass', 'metadata', 'fake_url', 'fake_port', 'fake_cases', 'python', 'node',
].sort()

export function requireControlledE2E(): E2EGrant {
  const token = process.env.E2E_FRONTEND_TOKEN ?? ''
  if (!/^[0-9a-f]{64}$/.test(token) || process.env.E2E_BACKEND_TOKEN
      || process.env.E2E_BACKEND_PURPOSE || process.env.E2E_CONTROL_TOKEN) {
    throw new Error('E2E_CONTROL: frontend requires only its independent supervisor capability')
  }
  const lease = path.join(fs.realpathSync('/tmp'), 'math-agent-e2e-resource.lock')
  const info = fs.lstatSync(lease)
  if (!info.isDirectory() || info.uid !== process.getuid?.() || (info.mode & 0o777) !== 0o700) {
    throw new Error('E2E_CONTROL: invalid durable lease')
  }
  const recordPath = path.join(lease, 'lease.json')
  const recordInfo = fs.lstatSync(recordPath)
  if (!recordInfo.isFile() || recordInfo.uid !== process.getuid?.() || recordInfo.nlink !== 1
      || (recordInfo.mode & 0o777) !== 0o600) {
    throw new Error('E2E_CONTROL: invalid durable lease record')
  }
  const record = JSON.parse(fs.readFileSync(recordPath, 'utf8'))
  if (record.protocol !== 2 || typeof record.repo !== 'string' || 'token_hash' in record
      || !record.token_hashes || typeof record.token_hashes !== 'object'
      || Object.keys(record.token_hashes).sort().join(',') !== 'api,frontend,setup,worker'
      || record.token_hashes.frontend !== createHash('sha256').update(token).digest('hex')) {
    throw new Error('E2E_CONTROL: frontend capability does not own this versioned durable lease')
  }
  // Fixed Node builtin only. A frontend token cannot claim/check any backend.
  const program = `
    const net = require('node:net');
    const socket = net.createConnection(process.argv[1]);
    let bytes = 0;
    socket.setTimeout(3000, () => { socket.destroy(); process.exitCode = 2 });
    socket.on('connect', () => socket.write(JSON.stringify({ protocol: 2,
      token: process.env.E2E_FRONTEND_TOKEN, action: 'frontend-context' }) + '\\n'));
    socket.on('data', data => { bytes += data.length; if (bytes > 65536) process.exit(2); process.stdout.write(data) });
    socket.on('error', () => { process.exitCode = 2 });
  `
  const result = spawnSync(process.execPath, ['-e', program, path.join(lease, 'control.sock')], {
    env: { NODE_ENV: 'test', E2E_FRONTEND_TOKEN: token }, encoding: 'utf8', timeout: 5_000, maxBuffer: 65536,
  })
  if (result.status !== 0 || result.error) throw new Error('E2E_CONTROL: live frontend capability was rejected')
  const grant = JSON.parse(result.stdout) as E2EGrant
  if (!grant || Object.keys(grant).sort().join(',') !== CONTEXT_KEYS.join(',')
      || grant.protocol !== 2 || grant.active !== true || grant.authorized_action !== 'frontend-context'
      || grant.run_id !== record.run_id || grant.repo !== record.repo
      || !/^[0-9a-f]{32}$/.test(grant.run_id)
      || grant.root !== path.join(fs.realpathSync('/tmp'), `math-agent-e2e-${grant.run_id}`)
      || grant.storage !== path.join(grant.root, 'storage')
      || grant.queue !== `metadata-analysis-e2e-${grant.run_id}`
      || !['0', '1'].includes(grant.auth_bypass) || typeof grant.metadata !== 'boolean'
      || !Number.isInteger(grant.fake_port) || grant.fake_port < 1024 || grant.fake_port > 65535
      || grant.fake_url !== `http://127.0.0.1:${grant.fake_port}/v1`
      || typeof grant.fake_cases !== 'string' || !path.isAbsolute(grant.python) || !path.isAbsolute(grant.node)
      || process.env.E2E_STORAGE_ROOT !== grant.storage
      || process.env.AUTH_BYPASS_FOR_TEST !== grant.auth_bypass
      || process.env.E2E_METADATA_QUEUE !== grant.queue
      || process.env.ENV !== 'testing' || process.env.E2E_ALLOW_RESET !== '1'
      || fs.realpathSync(process.cwd()) !== path.join(grant.root, 'frontend')) {
    throw new Error('E2E_CONTROL: frontend process does not match the exact non-private context')
  }
  return grant
}
