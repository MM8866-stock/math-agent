// Static, non-live contract tests for frontend/scripts/e2e-production.cjs.
//
// Nothing here is a live acceptance run: every case starts a child process in a
// throwaway owned run root under the real temporary directory, supplies a stub
// grant through the fixture's `tests/e2e/control.ts`, and stubs the Next
// `loadConfig`/`build` entry points with fixture modules under
// `node_modules/next`. The assertions only cover the declared production
// contract: cold load, fixed CLI actions, artifact/trace/static boundaries and
// the single start path. No browser, backend, Docker or network is used.
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { createHash, randomBytes } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

const CWD = process.cwd()
const FRONTEND = fs.existsSync(path.join(CWD, 'scripts', 'e2e-production.cjs'))
  ? CWD
  : path.resolve(CWD, 'frontend')
const HELPER = path.join(FRONTEND, 'scripts', 'e2e-production.cjs')
const NODE = process.execPath
const FIXED_ERROR = 'E2E_CONTROL: invalid or changed frontend production context'
const MARKER = 'E2E_FRONTEND_PRODUCTION_BUILD_OK'
const BUILD_TIMEOUT_MS = 30_000
// Frozen BASE under test. The BASE helper is the pre-fix file that snapshotted
// `.next` while pinned Next still held `.next/lock`.
const BASE_COMMIT = 'c36f950460f0a51337ea46a53cb5317b94c56f7c'
const BASE_HELPER_SHA = 'd24436e2e846f333148fdae35db64aab16e8da4df294d6327c5bba98d3086216'
const REAL_NEXT = path.join(FRONTEND, 'node_modules', 'next')
const REAL_LOCKFILE = path.join(REAL_NEXT, 'dist', 'build', 'lockfile.js')
const REAL_SWC = path.join(REAL_NEXT, 'dist', 'build', 'swc')

const created: string[] = []

afterEach(() => {
  for (const root of created.splice(0)) {
    const resolved = fs.realpathSync(root)
    const temporary = fs.realpathSync('/tmp')
    if (!resolved.startsWith(temporary + path.sep) || !path.basename(resolved).startsWith('math-agent-e2e-')) {
      throw new Error(`refusing to remove unexpected fixture path: ${resolved}`)
    }
    fs.rmSync(resolved, { recursive: true, force: true })
  }
})

interface Fixture {
  runId: string
  root: string
  frontend: string
  grantPath: string
  logPath: string
  serverLogPath: string
  emptyCwd: string
}

function makeFixture(options: { realLockfile?: boolean } = {}): Fixture {
  if (Number(process.versions.node.split('.')[0]) < 24) {
    throw new Error(`Node 24 or newer is required to load the TypeScript grant stub; got ${process.version}`)
  }
  const temporary = fs.realpathSync('/tmp')
  const runId = randomBytes(16).toString('hex')
  const root = path.join(temporary, `math-agent-e2e-${runId}`)
  fs.mkdirSync(root, { mode: 0o700 })
  created.push(root)
  const frontend = path.join(root, 'frontend')
  const directories = [
    'scripts',
    'tests/e2e',
    'node_modules/next/dist/server',
    'node_modules/next/dist/build',
    'node_modules/next/dist/lib',
    'node_modules/next/dist/shared/lib',
    'storage',
    'queue',
    'empty',
  ]
  for (const relative of directories) fs.mkdirSync(path.join(frontend, relative), { recursive: true })

  fs.copyFileSync(HELPER, path.join(frontend, 'scripts', 'e2e-production.cjs'))
  for (const name of ['assert-client-bundle.mjs', 'client-bundle-markers.mjs']) {
    fs.copyFileSync(path.join(FRONTEND, 'scripts', name), path.join(frontend, 'scripts', name))
  }
  fs.writeFileSync(path.join(frontend, 'package.json'), JSON.stringify({
    name: 'frontend', version: '0.1.0', private: true, dependencies: { next: '16.2.6' },
  }))
  fs.writeFileSync(path.join(frontend, 'tests', 'e2e', 'control.ts'), CONTROL_STUB)
  fs.writeFileSync(path.join(frontend, 'node_modules', 'next', 'package.json'),
    JSON.stringify({ name: 'next', version: '16.2.6', main: 'dist/server/next.js' }))
  fs.writeFileSync(path.join(frontend, 'node_modules', 'next', 'dist', 'server', 'config.js'), CONFIG_STUB)
  fs.writeFileSync(path.join(frontend, 'node_modules', 'next', 'dist', 'build', 'index.js'), BUILD_STUB)
  fs.writeFileSync(path.join(frontend, 'node_modules', 'next', 'dist', 'build', 'lockfile.js'),
    options.realLockfile ? realLockfileBridge() : LOCKFILE_STUB)
  fs.writeFileSync(path.join(frontend, 'node_modules', 'next', 'dist', 'lib', 'bundler.js'), BUNDLER_STUB)
  fs.writeFileSync(path.join(frontend, 'node_modules', 'next', 'dist', 'shared', 'lib', 'constants.js'),
    "module.exports = { PHASE_PRODUCTION_BUILD: 'phase-production-build' }\n")

  const fixture: Fixture = {
    runId,
    root,
    frontend,
    grantPath: path.join(root, 'grant.json'),
    logPath: path.join(root, 'stub.log'),
    serverLogPath: path.join(root, 'server.log'),
    emptyCwd: path.join(frontend, 'empty'),
  }
  writeGrant(fixture, runId)
  return fixture
}

function writeGrant(fixture: Fixture, runId: string, overrides: Record<string, unknown> = {}) {
  fs.writeFileSync(fixture.grantPath, JSON.stringify({
    protocol: 2,
    run_id: runId,
    active: true,
    authorized_action: 'frontend-context',
    repo: path.dirname(FRONTEND),
    root: fixture.root,
    storage: path.join(fixture.root, 'storage'),
    queue: path.join(fixture.root, 'queue'),
    auth_bypass: '0',
    metadata: false,
    fake_url: 'http://127.0.0.1:8000',
    fake_port: 19090,
    fake_cases: 'import_pipeline',
    python: '/usr/bin/python3',
    node: NODE,
    ...overrides,
  }))
}

function childEnv(fixture: Fixture, extra: Record<string, string> = {}): NodeJS.ProcessEnv {
  return {
    PATH: process.env.PATH ?? '/usr/bin:/bin',
    HOME: fixture.root,
    TMPDIR: fixture.root,
    LANG: 'C.UTF-8',
    NODE_ENV: 'test',
    NEXT_TELEMETRY_DISABLED: '1',
    PYTHONDONTWRITEBYTECODE: '1',
    E2E_FRONTEND_TOKEN: 'a'.repeat(64),
    E2E_CONTROL_PYTHON: '/usr/bin/python3',
    E2E_CONTROL_SCRIPT: path.join(fixture.frontend, 'scripts', 'e2e-production.cjs'),
    E2E_BACKEND_ROOT: fixture.root,
    E2E_FRONTEND_ROOT: fixture.frontend,
    E2E_START_BACKEND: '1',
    ENV: 'testing',
    E2E_ALLOW_RESET: '1',
    AUTH_BYPASS_FOR_TEST: '0',
    BACKEND_INTERNAL_URL: 'http://127.0.0.1:8000',
    E2E_TEST_GRANT: fixture.grantPath,
    E2E_TEST_LOG: fixture.logPath,
    E2E_TEST_SERVER_LOG: fixture.serverLogPath,
    ...extra,
  }
}

function builtFixture(): Fixture {
  const fixture = makeFixture()
  const build = runCli(fixture, ['build'])
  expect(build.status).toBe(0)
  expect(build.stdout).toContain(MARKER)
  return fixture
}

function contextRecord(fixture: Fixture): string {
  return path.join(fixture.frontend, '.next', 'e2e-production-context.json')
}

function helperPath(fixture: Fixture): string {
  return path.join(fixture.frontend, 'scripts', 'e2e-production.cjs')
}

function runCli(fixture: Fixture, args: string[], extra: Record<string, string> = {}) {
  return spawnSync(NODE, [helperPath(fixture), ...args], {
    cwd: fixture.frontend, env: childEnv(fixture, extra), encoding: 'utf8', timeout: BUILD_TIMEOUT_MS,
  })
}

function runExport(fixture: Fixture, program: string, extra: Record<string, string> = {}, cwd?: string) {
  return spawnSync(NODE, ['-e', program], {
    cwd: cwd ?? fixture.frontend,
    env: childEnv(fixture, extra),
    encoding: 'utf8',
    timeout: BUILD_TIMEOUT_MS,
  })
}

function events(fixture: Fixture): string[] {
  if (!fs.existsSync(fixture.logPath)) return []
  return fs.readFileSync(fixture.logPath, 'utf8').trim().split('\n').filter(Boolean)
}

function buildEvents(fixture: Fixture): Array<Record<string, unknown>> {
  return events(fixture)
    .filter((line) => line.startsWith('build:'))
    .map((line) => JSON.parse(line.slice('build:'.length)) as Record<string, unknown>)
}

function loadConfigEvents(fixture: Fixture): string[] {
  return events(fixture).filter((line) => line.startsWith('loadConfig:'))
}

function lockEvents(fixture: Fixture): string[] {
  return events(fixture).filter((line) => line.startsWith('lock:'))
}

function baseHelperSource(): string {
  const result = spawnSync('git', ['show', `${BASE_COMMIT}:frontend/scripts/e2e-production.cjs`], {
    cwd: FRONTEND, encoding: 'utf8', timeout: BUILD_TIMEOUT_MS,
  })
  expect(result.status, result.stderr ?? '').toBe(0)
  const source = result.stdout
  expect(createHash('sha256').update(source).digest('hex')).toBe(BASE_HELPER_SHA)
  return source
}

function expectRefused(
  fixture: Fixture,
  result: { status: number | null; stdout?: string | null; stderr?: string | null },
) {
  expect(result.status).toBe(1)
  const output = `${result.stdout ?? ''}\n${result.stderr ?? ''}`
  // One fixed message, no cause, no raw child output or owned path.
  expect((result.stderr ?? '').trim()).toBe(FIXED_ERROR)
  expect(output).not.toContain(MARKER)
  expect(output).not.toContain(fixture.root)
  expect(output).not.toContain('a'.repeat(64))
}

const CONTROL_STUB = `'use strict'
const fs = require('node:fs')
function note(event) {
  if (process.env.E2E_TEST_LOG) fs.appendFileSync(process.env.E2E_TEST_LOG, event + '\\n')
}
let handshakes = 0
note('control-loaded')
module.exports = {
  requireControlledE2E() {
    handshakes += 1
    note('handshake')
    const grant = JSON.parse(fs.readFileSync(process.env.E2E_TEST_GRANT, 'utf8'))
    if (grant.refuse === true) throw new Error('E2E_CONTROL: live frontend capability was rejected')
    if (typeof grant.refuse_after === 'number' && handshakes > grant.refuse_after) {
      throw new Error('E2E_CONTROL: live frontend capability was rejected')
    }
    delete grant.refuse
    delete grant.refuse_after
    return grant
  },
}
`

// Fixture provider for the pinned `Lockfile` contract. It creates a real file
// with O_EXCL (mode 0600, empty), registers its own exit cleanup exactly like
// pinned Next does, and can be told to fail, keep the file, or misbehave.
const LOCKFILE_STUB = `'use strict'
const fs = require('node:fs')
function note(event) {
  if (process.env.E2E_TEST_LOG) fs.appendFileSync(process.env.E2E_TEST_LOG, event + '\\n')
}
class Lockfile {
  constructor(bindings, nativeLockfile, file) {
    this.bindings = bindings
    this.nativeLockfile = nativeLockfile
    this.file = file
    this.listener = undefined
  }
  static tryAcquire(file, unlockOnExit = true, content) {
    if (process.env.E2E_TEST_LOCK_FAIL_ACQUIRE === '1') {
      note('lock:acquire-throw')
      const error = new Error('EIO: i/o error')
      error.code = 'EIO'
      throw error
    }
    let descriptor
    try {
      descriptor = fs.openSync(file, 'wx', 0o600)
    } catch (error) {
      if (error && error.code === 'EEXIST') return undefined
      throw error
    }
    fs.closeSync(descriptor)
    const lock = new Lockfile({ isWasm: false }, { fixture: true }, file)
    if (unlockOnExit) {
      const exitListener = () => {
        note('lock:exit-unlock')
        lock.unlockSync()
      }
      process.on('exit', exitListener)
      lock.listener = exitListener
    }
    return lock
  }
  static async acquireWithRetriesOrExit(file, processName, unlockOnExit = true, content) {
    const lock = Lockfile.tryAcquire(file, unlockOnExit, content)
    if (lock === undefined) {
      note('lock:unavailable:' + processName)
      process.exit(1)
    }
    return lock
  }
  async unlock() {
    if (process.env.E2E_TEST_LOCK_FAIL_UNLOCK === '1') {
      note('lock:unlock-throw')
      const error = new Error('EIO: unlock failed')
      error.code = 'EIO'
      throw error
    }
    note('lock:unlock')
    if (this.listener !== undefined) process.off('exit', this.listener)
    if (process.env.E2E_TEST_LOCK_KEEP_FILE !== '1' && this.file) {
      try {
        fs.rmSync(this.file)
      } catch (error) {
        if (!error || error.code !== 'ENOENT') throw error
      }
    }
  }
  unlockSync() {
    if (this.listener !== undefined) process.off('exit', this.listener)
    if (this.file) {
      try {
        fs.rmSync(this.file)
      } catch {}
    }
  }
}
module.exports = { Lockfile }
`

// Bridges the fixture's `next` package to the actually installed pinned Next
// and its native SWC binding. Test provider only: the helper under test still
// requires the lock through its fixed fixture path.
function realLockfileBridge(): string {
  return [
    "'use strict'",
    `const swc = require(${JSON.stringify(REAL_SWC)})`,
    `const real = require(${JSON.stringify(REAL_LOCKFILE)})`,
    'module.exports = { Lockfile: real.Lockfile, __loadBindings: () => swc.loadBindings() }',
    '',
  ].join('\n')
}


const CONFIG_STUB = `'use strict'
const fs = require('node:fs')
function note(event) {
  if (process.env.E2E_TEST_LOG) fs.appendFileSync(process.env.E2E_TEST_LOG, event + '\\n')
}
async function loadConfig(phase, dir, options) {
  note('loadConfig:' + JSON.stringify({ phase, dir, options }))
  const frontend = fs.realpathSync(dir)
  return {
    output: process.env.E2E_TEST_OUTPUT || 'standalone',
    distDir: process.env.E2E_TEST_DIST_DIR || '.next',
    outputFileTracingRoot: process.env.E2E_TEST_TRACING_ROOT || frontend,
  }
}
module.exports = { default: loadConfig }
`

const BUNDLER_STUB = `'use strict'
module.exports = { Bundler: { Webpack: 'webpack' } }
`

const BUILD_STUB = `'use strict'
const fs = require('node:fs')
const path = require('node:path')
function note(event) {
  if (process.env.E2E_TEST_LOG) fs.appendFileSync(process.env.E2E_TEST_LOG, event + '\\n')
}
async function build(...args) {
  const dir = args[0]
  note('build:' + JSON.stringify({ dir, rest: args.slice(1), nodeEnv: process.env.NODE_ENV }))
  const dist = path.join(dir, '.next')
  fs.mkdirSync(dist, { recursive: true })
  const lockfile = require('./lockfile.js')
  if (typeof lockfile.__loadBindings === 'function') await lockfile.__loadBindings()
  const Lockfile = lockfile.Lockfile
  const lockMode = process.env.E2E_TEST_LOCK_MODE || 'normal'
  const lockPath = path.join(dist, 'lock')
  if (lockMode === 'no-lock') {
    note('lock:skipped')
  } else if (lockMode === 'wrong-target') {
    await Lockfile.acquireWithRetriesOrExit(path.join(dist, 'other.lock'), 'next build')
  } else if (lockMode === 'wrong-name') {
    await Lockfile.acquireWithRetriesOrExit(lockPath, 'next dev')
  } else {
    const lock = await Lockfile.acquireWithRetriesOrExit(lockPath, 'next build')
    const info = fs.lstatSync(lockPath, { bigint: true })
    note('lock:acquire:' + JSON.stringify({
      instance: lock instanceof Lockfile,
      native: lock.nativeLockfile !== undefined,
      wasm: Boolean(lock.bindings && lock.bindings.isWasm === true),
      nativeUnlock: Boolean(lock.bindings && typeof lock.bindings.lockfileUnlockSync === 'function'),
      mode: Number(info.mode & 0o777n),
      size: Number(info.size),
      nlink: Number(info.nlink),
    }))
    if (lockMode === 'second-call') {
      await Lockfile.acquireWithRetriesOrExit(lockPath, 'next build')
    } else if (lockMode === 'tamper-descriptor') {
      Lockfile.acquireWithRetriesOrExit = async function replaced() { throw new Error('descriptor replaced') }
    } else if (lockMode === 'modify-lock') {
      fs.appendFileSync(lockPath, 'x')
    } else if (lockMode === 'replace-lock') {
      fs.rmSync(lockPath)
      fs.writeFileSync(lockPath, '', { mode: 0o600 })
    }
  }
  fs.mkdirSync(path.join(dist, 'server'), { recursive: true })
  fs.mkdirSync(path.join(dist, 'static', 'chunks'), { recursive: true })
  fs.writeFileSync(path.join(dist, 'BUILD_ID'), process.env.E2E_TEST_BUILD_ID || 'fixture-build-id')
  fs.writeFileSync(path.join(dist, 'required-server-files.json'), JSON.stringify({
    relativeAppDir: process.env.E2E_TEST_RELATIVE_APP_DIR || '', config: {},
  }))
  fs.writeFileSync(path.join(dist, 'static', 'chunks', 'app.js'),
    process.env.E2E_TEST_STATIC || 'console.log("fixture")\\n')
  const staticEntries = Number(process.env.E2E_TEST_STATIC_DIR_ENTRIES || '0')
  if (staticEntries > 0) {
    const many = path.join(dist, 'static', 'many')
    fs.mkdirSync(many, { recursive: true })
    for (let index = 0; index < staticEntries; index += 1) {
      fs.writeFileSync(path.join(many, 'f' + String(index).padStart(3, '0') + '.js'), '')
    }
  }
  const files = process.env.E2E_TEST_NFT
    ? JSON.parse(process.env.E2E_TEST_NFT)
    : ['../../node_modules/next/package.json']
  fs.writeFileSync(path.join(dist, 'server', 'app.nft.json'), JSON.stringify({ version: 1, files }))
  if (process.env.E2E_TEST_STATIC_SYMLINK === '1') {
    fs.symlinkSync('/etc/hosts', path.join(dist, 'static', 'chunks', 'link.js'))
  }
  const standalone = path.join(dist, 'standalone')
  fs.mkdirSync(path.join(standalone, '.next'), { recursive: true })
  fs.mkdirSync(path.join(standalone, 'node_modules', 'next'), { recursive: true })
  fs.writeFileSync(path.join(standalone, '.next', 'BUILD_ID'),
    process.env.E2E_TEST_STANDALONE_BUILD_ID || process.env.E2E_TEST_BUILD_ID || 'fixture-build-id')
  const nextPackage = path.join(standalone, 'node_modules', 'next', 'package.json')
  if (process.env.E2E_TEST_NEXT_PACKAGE_SYMLINK === '1') {
    fs.writeFileSync(path.join(dist, 'real-next-package.json'), '{"name":"next","version":"16.2.6"}')
    fs.symlinkSync(path.join(dist, 'real-next-package.json'), nextPackage)
  } else {
    fs.writeFileSync(nextPackage, '{"name":"next","version":"16.2.6"}')
  }
  fs.writeFileSync(path.join(standalone, 'server.js'), [
    "'use strict'",
    "const fs = require('node:fs')",
    "if (process.env.E2E_TEST_LOG) fs.appendFileSync(process.env.E2E_TEST_LOG, 'server-load' + String.fromCharCode(10))",
    "if (process.env.E2E_TEST_SERVER_LOG) fs.appendFileSync(process.env.E2E_TEST_SERVER_LOG, JSON.stringify({ pid: process.pid, cwd: process.cwd(), HOSTNAME: process.env.HOSTNAME, PORT: process.env.PORT, NODE_ENV: process.env.NODE_ENV }) + String.fromCharCode(10))",
    'module.exports = {}',
  ].join('\\n'))
  if (lockMode === 'build-reject') throw new Error('fixture build failed after acquiring the lock')
}
module.exports = { default: build }
`

describe('e2e-production.cjs cold load and fixed actions', () => {
  it('loads without a grant, file write, marker or control handshake', () => {
    const fixture = makeFixture()
    const result = runExport(fixture, [
      `const moduleExports = require(${JSON.stringify(helperPath(fixture))})`,
      "if (typeof moduleExports.runProduction !== 'function') process.exit(3)",
    ].join(';'), {}, fixture.emptyCwd)
    expect(result.status).toBe(0)
    expect(result.stdout).toBe('')
    expect(result.stderr).toBe('')
    expect(fs.readdirSync(fixture.emptyCwd)).toEqual([])
    expect(events(fixture)).toEqual([])
    expect(fs.existsSync(path.join(fixture.frontend, '.next'))).toBe(false)
  })

  it('refuses every action other than the two fixed verbs without a handshake', () => {
    for (const args of [[], ['dev'], ['build', 'extra'], ['start', '--port', '3001'], ['--build'], ['BUILD']]) {
      const fixture = makeFixture()
      const result = runCli(fixture, args)
      expect(result.status, `args=${JSON.stringify(args)}`).toBe(1)
      expect((result.stderr ?? '').trim(), `args=${JSON.stringify(args)}`).toBe(FIXED_ERROR)
      expect(result.stdout, `args=${JSON.stringify(args)}`).toBe('')
      expect(events(fixture)).toEqual([])
      expect(fs.existsSync(path.join(fixture.frontend, '.next'))).toBe(false)
    }
  })

  it('reports the single fixed error when the grant supplier refuses', () => {
    const fixture = makeFixture()
    writeGrant(fixture, fixture.runId, { refuse: true })
    const result = runCli(fixture, ['build'])
    expectRefused(fixture, result)
    expect(buildEvents(fixture)).toEqual([])
    expect(fs.existsSync(path.join(fixture.frontend, '.next'))).toBe(false)
  })
})

describe('e2e-production.cjs makeFiles acquisition cleanup', () => {
  // These two cases run runProduction in-process against real files and real OS
  // descriptors. The fixture (owned root, frontend and grant stub) is created
  // before any fs shim is installed; the shim only makes one real syscall fail.
  // They prove the acquired descriptors themselves are closed (EBADF), not that
  // a mocked close counter advanced.
  async function runBuildWithFailure(
    fixture: Fixture,
    install: () => () => void,
  ): Promise<Error | null> {
    const previousCwd = process.cwd()
    const saved = {
      startBackend: process.env.E2E_START_BACKEND,
      grant: process.env.E2E_TEST_GRANT,
      log: process.env.E2E_TEST_LOG,
    }
    process.chdir(fixture.frontend)
    process.env.E2E_START_BACKEND = '1'
    process.env.E2E_TEST_GRANT = fixture.grantPath
    process.env.E2E_TEST_LOG = fixture.logPath
    const restore = install()
    let failure: Error | null = null
    try {
      const { runProduction } = createRequire(helperPath(fixture))(helperPath(fixture)) as {
        runProduction: (mode: string) => Promise<void>
      }
      try {
        await runProduction('build')
      } catch (error) {
        failure = error as Error
      }
    } finally {
      restore()
      process.chdir(previousCwd)
      for (const [key, value] of [
        ['E2E_START_BACKEND', saved.startBackend],
        ['E2E_TEST_GRANT', saved.grant],
        ['E2E_TEST_LOG', saved.log],
      ] as const) {
        if (value === undefined) delete process.env[key]
        else process.env[key] = value
      }
    }
    return failure
  }

  it('closes the provisional descriptor when the first fstat fails with EIO', async () => {
    const fixture = makeFixture()
    const before = treeSnapshot(fixture.frontend)
    const mutable = fs as unknown as { openSync: typeof fs.openSync; fstatSync: typeof fs.fstatSync }
    const realOpen = fs.openSync
    const realFstat = fs.fstatSync
    const opened: number[] = []
    let injected = false
    const failure = await runBuildWithFailure(fixture, () => {
      mutable.openSync = ((...args: Parameters<typeof fs.openSync>) => {
        const fd = realOpen(...args)
        opened.push(fd)
        return fd
      }) as typeof fs.openSync
      mutable.fstatSync = ((fd: number, ...rest: unknown[]) => {
        if (!injected && opened.length === 1 && fd === opened[0]) {
          injected = true
          const error = new Error('EIO: i/o error') as NodeJS.ErrnoException
          error.code = 'EIO'
          throw error
        }
        return (realFstat as (...inner: unknown[]) => unknown)(fd, ...rest)
      }) as typeof fs.fstatSync
      return () => {
        mutable.openSync = realOpen
        mutable.fstatSync = realFstat
      }
    })
    expect(failure).not.toBeNull()
    expect(failure?.message).toBe(FIXED_ERROR)
    expect(failure?.cause).toBeUndefined()
    expect(opened).toHaveLength(1)
    for (const fd of opened) expect(() => realFstat(fd)).toThrow(/EBADF/)
    // The failed acquisition must not create, replace or chmod owned files.
    expect(treeSnapshot(fixture.frontend)).toEqual(before)
  })

  it('closes the root descriptor when the second directory open fails', async () => {
    const fixture = makeFixture()
    const before = treeSnapshot(fixture.frontend)
    const mutable = fs as unknown as { openSync: typeof fs.openSync }
    const realOpen = fs.openSync
    const opened: number[] = []
    const failure = await runBuildWithFailure(fixture, () => {
      mutable.openSync = ((...args: Parameters<typeof fs.openSync>) => {
        const target = args[0]
        if (typeof target === 'string' && target === fixture.frontend) {
          const error = new Error('EACCES: permission denied') as NodeJS.ErrnoException
          error.code = 'EACCES'
          throw error
        }
        const fd = realOpen(...args)
        opened.push(fd)
        return fd
      }) as typeof fs.openSync
      return () => {
        mutable.openSync = realOpen
      }
    })
    expect(failure).not.toBeNull()
    expect(failure?.message).toBe(FIXED_ERROR)
    expect(failure?.cause).toBeUndefined()
    expect(opened).toHaveLength(1)
    for (const fd of opened) expect(() => fs.fstatSync(fd)).toThrow(/EBADF/)
    expect(treeSnapshot(fixture.frontend)).toEqual(before)
  })
})

describe('e2e-production.cjs directory entry budget', () => {
  // The shipped budget is 64_000, which is not practical to materialize in a
  // unit test. These cases copy the helper into the fixture and lower only that
  // copy's MAX_ENTRIES. They prove the mechanism (bounded enumeration, fixed
  // refusal and descriptor closure), not the real 64K limit.
  const PRODUCT_BUDGET = 'const MAX_ENTRIES = 64_000'

  function lowerEntryBudget(fixture: Fixture, value: number): void {
    const product = fs.readFileSync(HELPER, 'utf8')
    expect(product.split(PRODUCT_BUDGET), 'product budget line must be unique').toHaveLength(2)
    const copyPath = helperPath(fixture)
    const copy = fs.readFileSync(copyPath, 'utf8')
    expect(copy.split(PRODUCT_BUDGET), 'fixture copy must start from the product line').toHaveLength(2)
    const replacement = `const MAX_ENTRIES = ${value}`
    const lowered = copy.replace(PRODUCT_BUDGET, replacement)
    expect(lowered).not.toContain('64_000')
    expect(lowered.split(replacement), 'lowered line must be unique').toHaveLength(2)
    fs.writeFileSync(copyPath, lowered)
    // The shipped product constant must stay untouched.
    expect(fs.readFileSync(HELPER, 'utf8').split(PRODUCT_BUDGET)).toHaveLength(2)
  }

  interface DirTrace {
    target: string
    reads: number
    dir: fs.Dir
  }

  function expectClosed(entry: DirTrace): void {
    // Node exposes ERR_DIR_CLOSED as the error code; the message itself does
    // not contain the code string.
    let caught: NodeJS.ErrnoException | null = null
    try {
      entry.dir.readSync()
    } catch (error) {
      caught = error as NodeJS.ErrnoException
    }
    expect(caught?.code).toBe('ERR_DIR_CLOSED')
  }

  function instrumentDirectories(plan: { failReadAt?: number } = {}) {
    const mutable = fs as unknown as {
      opendirSync: typeof fs.opendirSync
      readdirSync: typeof fs.readdirSync
    }
    const realOpendir = fs.opendirSync
    const realReaddir = fs.readdirSync
    const dirs: DirTrace[] = []
    const readdirPaths: string[] = []
    mutable.readdirSync = ((target: fs.PathLike, ...rest: unknown[]) => {
      readdirPaths.push(String(target))
      return (realReaddir as (...inner: unknown[]) => unknown)(target, ...rest)
    }) as typeof fs.readdirSync
    mutable.opendirSync = ((target: fs.PathLike, ...rest: unknown[]) => {
      const dir = (realOpendir as (...inner: unknown[]) => fs.Dir)(target, ...rest)
      const trace: DirTrace = { target: String(target), reads: 0, dir }
      const realRead = dir.readSync.bind(dir)
      ;(dir as unknown as { readSync: (...inner: unknown[]) => unknown }).readSync = (...args: unknown[]) => {
        trace.reads += 1
        if (plan.failReadAt !== undefined && trace.reads === plan.failReadAt) {
          const error = new Error('EIO: i/o error') as NodeJS.ErrnoException
          error.code = 'EIO'
          throw error
        }
        return (realRead as (...inner: unknown[]) => unknown)(...args)
      }
      dirs.push(trace)
      return dir
    }) as typeof fs.opendirSync
    return {
      dirs,
      readdirPaths,
      restore() {
        mutable.opendirSync = realOpendir
        mutable.readdirSync = realReaddir
      },
    }
  }

  async function runBuildInProcess(
    fixture: Fixture,
    extraEnv: Record<string, string>,
    install: () => () => void,
  ): Promise<{ failure: Error | null; stdout: string }> {
    const keys = ['E2E_START_BACKEND', 'E2E_TEST_GRANT', 'E2E_TEST_LOG', ...Object.keys(extraEnv)]
    const saved = new Map(keys.map((key) => [key, process.env[key]]))
    const previousCwd = process.cwd()
    process.chdir(fixture.frontend)
    process.env.E2E_START_BACKEND = '1'
    process.env.E2E_TEST_GRANT = fixture.grantPath
    process.env.E2E_TEST_LOG = fixture.logPath
    for (const [key, value] of Object.entries(extraEnv)) process.env[key] = value
    const restore = install()
    const chunks: string[] = []
    const realWrite = process.stdout.write.bind(process.stdout)
    process.stdout.write = ((chunk: unknown, ...rest: unknown[]) => {
      chunks.push(String(chunk))
      return (realWrite as (...inner: unknown[]) => boolean)(chunk, ...rest)
    }) as typeof process.stdout.write
    let failure: Error | null = null
    try {
      const { runProduction } = createRequire(helperPath(fixture))(helperPath(fixture)) as {
        runProduction: (mode: string) => Promise<void>
      }
      try {
        await runProduction('build')
      } catch (error) {
        failure = error as Error
      }
    } finally {
      process.stdout.write = realWrite
      restore()
      process.chdir(previousCwd)
      for (const key of keys) {
        const value = saved.get(key)
        if (value === undefined) delete process.env[key]
        else process.env[key] = value
      }
    }
    return { failure, stdout: chunks.join('') }
  }

  it('refuses a directory past the remaining entry budget without enumerating it fully', async () => {
    const fixture = makeFixture()
    lowerEntryBudget(fixture, 40)
    const many = path.join(fixture.frontend, '.next', 'static', 'many')
    const trace = instrumentDirectories()
    let failure: Error | null = null
    let stdout = ''
    try {
      const result = await runBuildInProcess(
        fixture,
        { E2E_TEST_STATIC_DIR_ENTRIES: '100' },
        () => trace.restore,
      )
      failure = result.failure
      stdout = result.stdout
    } finally {
      trace.restore()
    }
    expect(failure).not.toBeNull()
    expect(failure?.message).toBe(FIXED_ERROR)
    expect(failure?.cause).toBeUndefined()
    expect(stdout).not.toContain(MARKER)
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    // The over-budget directory must be consumed through opendir/readSync and
    // rejected after at most the remaining budget, never fully materialized.
    expect(trace.readdirPaths.filter((target) => target === many || target.startsWith(many + path.sep))).toEqual([])
    const observed = trace.dirs.filter((entry) => entry.target === many)
    expect(observed).toHaveLength(1)
    expect(observed[0].reads).toBeGreaterThan(0)
    expect(observed[0].reads).toBeLessThan(100)
    expect(observed[0].reads).toBeLessThanOrEqual(40)
    expectClosed(observed[0])
    // Enumeration must not delete or rewrite the owned directory it rejected.
    expect(treeSnapshot(many)).toHaveLength(100)
  })

  it('closes every directory handle after a normal build', async () => {
    const fixture = makeFixture()
    lowerEntryBudget(fixture, 40)
    const trace = instrumentDirectories()
    let result: { failure: Error | null; stdout: string } | null = null
    try {
      result = await runBuildInProcess(fixture, {}, () => trace.restore)
    } finally {
      trace.restore()
    }
    expect(result?.failure).toBeNull()
    expect(result?.stdout).toContain(MARKER)
    expect(trace.dirs.length).toBeGreaterThan(0)
    for (const entry of trace.dirs) expectClosed(entry)
  })

  it('closes the directory handle when readSync fails mid-enumeration', async () => {
    const fixture = makeFixture()
    lowerEntryBudget(fixture, 40)
    const trace = instrumentDirectories({ failReadAt: 2 })
    let failure: Error | null = null
    try {
      const result = await runBuildInProcess(fixture, {}, () => trace.restore)
      failure = result.failure
    } finally {
      trace.restore()
    }
    expect(failure).not.toBeNull()
    expect(failure?.message).toBe(FIXED_ERROR)
    expect(failure?.cause).toBeUndefined()
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    expect(trace.dirs.length).toBeGreaterThan(0)
    for (const entry of trace.dirs) expectClosed(entry)
  })
})

describe('e2e-production.cjs production build', () => {
  it('builds once with production env, verifies the owned artifacts and copies static bytes independently', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'])
    expect(result.stderr).toBe('')
    expect(result.status).toBe(0)
    const stdoutLines = (result.stdout ?? '').trim().split('\n')
    expect(stdoutLines.at(-1)).toBe(`${MARKER}:${fixture.runId}`)
    expect((result.stdout ?? '').match(new RegExp(MARKER, 'g'))).toHaveLength(1)

    const order = events(fixture)
    const handshakes = order.filter((line) => line === 'handshake')
    // The helper re-handshakes after the build so a run/root change cannot
    // announce a build that the original grant no longer authorizes.
    expect(handshakes.length).toBeGreaterThanOrEqual(2)
    expect(order[0]).toBe('control-loaded')
    const firstHandshake = order.indexOf('handshake')
    const configCall = order.findIndex((line) => line.startsWith('loadConfig:'))
    const buildCall = order.findIndex((line) => line.startsWith('build:'))
    const lastHandshake = order.lastIndexOf('handshake')
    expect(firstHandshake).toBeGreaterThanOrEqual(0)
    expect(configCall).toBeGreaterThan(firstHandshake)
    expect(buildCall).toBeGreaterThan(configCall)
    expect(lastHandshake).toBeGreaterThan(buildCall)
    const loadConfig = JSON.parse(loadConfigEvents(fixture)[0].slice('loadConfig:'.length)) as {
      phase: string; dir: string; options: Record<string, unknown>
    }
    expect(loadConfig.phase).toBe('phase-production-build')
    expect(loadConfig.dir).toBe(fs.realpathSync(fixture.frontend))
    expect(loadConfig.options).toEqual({
      bundler: 'webpack', reactProductionProfiling: false, debugPrerender: false, silent: true,
    })
    expect(buildEvents(fixture)).toHaveLength(1)
    expect(buildEvents(fixture)[0]).toMatchObject({
      dir: fs.realpathSync(fixture.frontend),
      rest: [false, false, false, false, false, false, 'webpack'],
      nodeEnv: 'production',
    })

    const dist = path.join(fixture.frontend, '.next')
    expect(fs.readFileSync(path.join(dist, 'BUILD_ID'), 'utf8')).toBe('fixture-build-id')
    expect(fs.readFileSync(path.join(dist, 'standalone', '.next', 'BUILD_ID'), 'utf8')).toBe('fixture-build-id')
    expect(JSON.parse(fs.readFileSync(path.join(dist, 'required-server-files.json'), 'utf8')).relativeAppDir).toBe('')
    const standalonePackage = path.join(dist, 'standalone', 'node_modules', 'next', 'package.json')
    const packageStat = fs.lstatSync(standalonePackage)
    expect(packageStat.isFile()).toBe(true)
    expect(packageStat.nlink).toBe(1)
    expect(JSON.parse(fs.readFileSync(standalonePackage, 'utf8')).version).toBe('16.2.6')
    const source = path.join(dist, 'static', 'chunks', 'app.js')
    const copied = path.join(dist, 'standalone', '.next', 'static', 'chunks', 'app.js')
    expect(fs.readFileSync(copied)).toEqual(fs.readFileSync(source))
    expect(fs.statSync(copied).ino).not.toBe(fs.statSync(source).ino)
  })

  it('refuses to build over an existing .next without deleting it', () => {
    const fixture = makeFixture()
    const dist = path.join(fixture.frontend, '.next')
    fs.mkdirSync(dist)
    fs.writeFileSync(path.join(dist, 'keep.txt'), 'pre-existing')
    const result = runCli(fixture, ['build'])
    expectRefused(fixture, result)
    expect(fs.readFileSync(path.join(dist, 'keep.txt'), 'utf8')).toBe('pre-existing')
    expect(buildEvents(fixture)).toEqual([])
  })

  it('refuses a tracing root that is not the owned frontend before building', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_TRACING_ROOT: path.join(fixture.root, 'foreign') })
    expectRefused(fixture, result)
    const loadConfig = JSON.parse(loadConfigEvents(fixture)[0].slice('loadConfig:'.length)) as { phase: string }
    expect(loadConfig.phase).toBe('phase-production-build')
    expect(buildEvents(fixture)).toEqual([])
  })

  it('refuses a non-standalone output or a changed distDir before building', () => {
    for (const extra of [{ E2E_TEST_OUTPUT: 'export' }, { E2E_TEST_DIST_DIR: 'build' }] as Array<Record<string, string>>) {
      const fixture = makeFixture()
      const result = runCli(fixture, ['build'], extra)
      expectRefused(fixture, result)
      expect(buildEvents(fixture), JSON.stringify(extra)).toEqual([])
    }
  })

  it('refuses a build whose relativeAppDir is not exactly empty', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_RELATIVE_APP_DIR: 'frontend' })
    expectRefused(fixture, result)
    expect(buildEvents(fixture)).toHaveLength(1)
    expect(result.stdout).not.toContain(MARKER)
  })

  it('refuses mismatched source and standalone BUILD_ID values', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_STANDALONE_BUILD_ID: 'different-build-id' })
    expectRefused(fixture, result)
    expect(buildEvents(fixture)).toHaveLength(1)
  })

  it('refuses a symlinked standalone Next package or a symlinked static entry', () => {
    for (const extra of [{ E2E_TEST_NEXT_PACKAGE_SYMLINK: '1' }, { E2E_TEST_STATIC_SYMLINK: '1' }] as Array<Record<string, string>>) {
      const fixture = makeFixture()
      const result = runCli(fixture, ['build'], extra)
      expectRefused(fixture, result)
      expect(result.stdout).not.toContain(MARKER)
    }
  })

  it('allows legal parent-relative trace entries inside the owned frontend and refuses escaping ones', () => {
    const accepted = makeFixture()
    const legal = runCli(accepted, ['build'], {
      E2E_TEST_NFT: JSON.stringify(['../../node_modules/next/package.json']),
    })
    expect(legal.status).toBe(0)
    expect(legal.stdout).toContain(MARKER)

    const refused = makeFixture()
    const escaping = runCli(refused, ['build'], {
      E2E_TEST_NFT: JSON.stringify(['../../../outside.json']),
    })
    expectRefused(refused, escaping)
  })

  it('refuses a frontend/public tree that appeared without a production policy', () => {
    const fixture = makeFixture()
    fs.mkdirSync(path.join(fixture.frontend, 'public'))
    fs.writeFileSync(path.join(fixture.frontend, 'public', 'index.html'), 'fixture')
    const result = runCli(fixture, ['build'])
    expectRefused(fixture, result)
  })

  it('refuses a production bundle that leaks the backend rewrite target', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_STATIC: 'console.log("127.0.0.1:8000")' })
    expectRefused(fixture, result)
    expect(buildEvents(fixture)).toHaveLength(1)
  })
})


describe('e2e-production.cjs production start', () => {
  it('requires an already verified build and never starts without it', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['start'])
    expectRefused(fixture, result)
    expect(buildEvents(fixture)).toEqual([])
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
  })

  it('loads the verified server in this process with the fixed production host, port and env', () => {
    const fixture = builtFixture()
    const program = [
      `const { runProduction } = require(${JSON.stringify(helperPath(fixture))})`,
      "runProduction('start').then(() => console.log('START_PID:' + process.pid)).catch((error) => { console.error(error && error.message); process.exit(1) })",
    ].join(';')
    const result = runExport(fixture, program)
    expect(result.stderr).toBe('')
    expect(result.status).toBe(0)
    const pidLine = (result.stdout ?? '').trim().split('\n').find((line) => line.startsWith('START_PID:'))
    expect(pidLine).toBeDefined()
    const wrapperPid = Number(pidLine?.slice('START_PID:'.length))
    const observed = JSON.parse(fs.readFileSync(fixture.serverLogPath, 'utf8').trim())
    expect(observed).toMatchObject({
      pid: wrapperPid, HOSTNAME: '127.0.0.1', PORT: '3000', NODE_ENV: 'production',
    })
    // A replacement server process would have a different pid and would have
    // been spawned by the helper; the recorded pid proves the in-process load.
    expect(observed.pid).toBe(wrapperPid)
    const order = events(fixture)
    const lastHandshake = order.lastIndexOf('handshake')
    const serverLoad = order.indexOf('server-load')
    expect(lastHandshake).toBeGreaterThanOrEqual(0)
    expect(serverLoad).toBeGreaterThan(lastHandshake)
    expect(buildEvents(fixture)).toHaveLength(1)
  })

  it('refuses a tampered artifact instead of repairing it', () => {
    const fixture = builtFixture()
    const nextPackage = path.join(fixture.frontend, '.next', 'standalone', 'node_modules', 'next', 'package.json')
    const target = path.join(fixture.frontend, '.next', 'real-next-package.json')
    fs.writeFileSync(target, '{"name":"next","version":"16.2.6"}')
    fs.rmSync(nextPackage)
    fs.symlinkSync(target, nextPackage)
    const result = runCli(fixture, ['start'])
    expectRefused(fixture, result)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
  })

  it('does not rebuild or mutate verified artifacts on start', () => {
    const fixture = builtFixture()
    const snapshot = treeSnapshot(path.join(fixture.frontend, '.next'))
    const result = runCli(fixture, ['start'])
    expect(result.status, result.stderr ?? '').toBe(0)
    expect(buildEvents(fixture)).toHaveLength(1)
    expect(treeSnapshot(path.join(fixture.frontend, '.next'))).toEqual(snapshot)
  })
})

describe('e2e-production.cjs production context record', () => {
  it('writes a single 0600 record with exactly the five fixed keys', () => {
    const fixture = makeFixture()
    const build = runCli(fixture, ['build'])
    expect(build.status).toBe(0)
    const recordPath = contextRecord(fixture)
    const stat = fs.lstatSync(recordPath)
    expect(stat.isFile()).toBe(true)
    expect(stat.nlink).toBe(1)
    expect(stat.mode & 0o777).toBe(0o600)
    const record = JSON.parse(fs.readFileSync(recordPath, 'utf8')) as Record<string, unknown>
    expect(Object.keys(record).sort()).toEqual(
      ['build_id', 'output_digest', 'protocol', 'run_id', 'static_digest'],
    )
    expect(record.protocol).toBe(1)
    expect(record.run_id).toBe(fixture.runId)
    for (const key of ['build_id', 'output_digest', 'static_digest']) {
      expect(typeof record[key], key).toBe('string')
      expect((record[key] as string).length, key).toBeGreaterThan(0)
    }
  })

  it('refuses start when the record is missing and never recreates it', () => {
    const fixture = builtFixture()
    const recordPath = contextRecord(fixture)
    fs.rmSync(recordPath)
    const result = runCli(fixture, ['start'])
    expectRefused(fixture, result)
    expect(fs.existsSync(recordPath)).toBe(false)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
  })

  it('refuses start when the record run, build or digests were tampered with', () => {
    const mutations: Array<(record: Record<string, unknown>) => void> = [
      (record) => { record.run_id = 'c'.repeat(32) },
      (record) => { record.build_id = 'other-build-id' },
      (record) => { record.output_digest = '0'.repeat((record.output_digest as string).length) },
      (record) => { record.static_digest = '0'.repeat((record.static_digest as string).length) },
    ]
    for (const mutate of mutations) {
      const fixture = builtFixture()
      const recordPath = contextRecord(fixture)
      const record = JSON.parse(fs.readFileSync(recordPath, 'utf8')) as Record<string, unknown>
      mutate(record)
      fs.writeFileSync(recordPath, JSON.stringify(record))
      const result = runCli(fixture, ['start'])
      expectRefused(fixture, result)
      // The record is read-only input for start: no repair, no rewrite.
      expect(JSON.parse(fs.readFileSync(recordPath, 'utf8'))).toEqual(record)
      expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    }
  })

  it('refuses start when verified regular bytes were rewritten after the build', () => {
    const targets = [
      ['.next', 'standalone', 'server.js'],
      ['.next', 'standalone', '.next', 'static', 'chunks', 'app.js'],
      ['.next', 'static', 'chunks', 'app.js'],
    ]
    for (const target of targets) {
      const fixture = builtFixture()
      fs.appendFileSync(path.join(fixture.frontend, ...target), '\n// rewritten after build\n')
      const result = runCli(fixture, ['start'])
      expectRefused(fixture, result)
      expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    }
  })
})

describe('e2e-production.cjs build lock retirement', () => {
  it('retires the real file lock before the record snapshot and while the build process is alive', () => {
    const fixture = makeFixture()
    const program = [
      "'use strict'",
      "const fs = require('node:fs')",
      `const lockfile = require(${JSON.stringify(path.join(fixture.frontend, 'node_modules', 'next', 'dist', 'build', 'lockfile.js'))})`,
      "const original = Object.getOwnPropertyDescriptor(lockfile.Lockfile, 'acquireWithRetriesOrExit')",
      `const { runProduction } = require(${JSON.stringify(helperPath(fixture))})`,
      "runProduction('build').then(() => {",
      "  const current = Object.getOwnPropertyDescriptor(lockfile.Lockfile, 'acquireWithRetriesOrExit')",
      "  console.log('ALIVE:' + JSON.stringify({",
      "    lockAbsent: !fs.existsSync('.next/lock'),",
      "    record: fs.existsSync('.next/e2e-production-context.json'),",
      "    descriptorRestored: current.value === original.value && current.writable === original.writable && current.enumerable === original.enumerable && current.configurable === original.configurable,",
      '  }))',
      "}).catch((error) => { console.error(error && error.message); process.exit(1) })",
    ].join('\n')
    const result = runExport(fixture, program)
    expect(result.status, result.stderr ?? '').toBe(0)
    const aliveLine = (result.stdout ?? '').split('\n').find((line) => line.startsWith('ALIVE:'))
    expect(aliveLine, result.stdout ?? '').toBeDefined()
    expect(JSON.parse((aliveLine as string).slice('ALIVE:'.length))).toEqual({
      lockAbsent: true, record: true, descriptorRestored: true,
    })
    const observed = lockEvents(fixture)
    const acquireIndex = observed.findIndex((line) => line.startsWith('lock:acquire:'))
    const unlockIndex = observed.indexOf('lock:unlock')
    expect(observed.filter((line) => line.startsWith('lock:acquire:'))).toHaveLength(1)
    expect(observed.filter((line) => line === 'lock:unlock')).toHaveLength(1)
    expect(observed).not.toContain('lock:exit-unlock')
    expect(acquireIndex).toBeGreaterThanOrEqual(0)
    expect(unlockIndex).toBeGreaterThan(acquireIndex)
    expect(JSON.parse(observed[acquireIndex].slice('lock:acquire:'.length))).toMatchObject({
      instance: true, mode: 0o600, size: 0, nlink: 1,
    })
    // An independent start subprocess re-reads the record and agrees with the
    // tree the retired lock left behind.
    const start = runCli(fixture, ['start'])
    expect(start.status, start.stderr ?? '').toBe(0)
    expect(fs.readFileSync(fixture.serverLogPath, 'utf8')).toContain('"PORT":"3000"')
    expect(fs.existsSync(path.join(fixture.frontend, '.next', 'lock'))).toBe(false)
  })

  it('makes BASE build records unverifiable while the new helper start still refuses them read-only', () => {
    const fixture = makeFixture()
    fs.writeFileSync(helperPath(fixture), baseHelperSource())
    const program = [
      "'use strict'",
      "const fs = require('node:fs')",
      `const { runProduction } = require(${JSON.stringify(helperPath(fixture))})`,
      "runProduction('build').then(() => {",
      "  const record = JSON.parse(fs.readFileSync('.next/e2e-production-context.json', 'utf8'))",
      "  console.log('BASE:' + JSON.stringify({ lockPresentAtRecord: fs.existsSync('.next/lock'), keys: Object.keys(record).sort() }))",
      "}).catch((error) => { console.error(error && error.message); process.exit(1) })",
    ].join('\n')
    const result = runExport(fixture, program)
    expect(result.status, result.stderr ?? '').toBe(0)
    expect(result.stdout).toContain(MARKER)
    const baseLine = (result.stdout ?? '').split('\n').find((line) => line.startsWith('BASE:'))
    expect(baseLine, result.stdout ?? '').toBeDefined()
    expect(JSON.parse((baseLine as string).slice('BASE:'.length))).toEqual({
      lockPresentAtRecord: true,
      keys: ['build_id', 'output_digest', 'protocol', 'run_id', 'static_digest'],
    })
    // Pinned Next's own exit listener deletes the empty lock after the record.
    expect(fs.existsSync(path.join(fixture.frontend, '.next', 'lock'))).toBe(false)
    const baseStart = runCli(fixture, ['start'])
    expectRefused(fixture, baseStart)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    // The fixed helper refuses the stale BASE record too, and repairs nothing.
    fs.copyFileSync(HELPER, helperPath(fixture))
    const fixedStart = runCli(fixture, ['start'])
    expectRefused(fixture, fixedStart)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    expect(fs.existsSync(path.join(fixture.frontend, '.next', 'lock'))).toBe(false)
  })
})

describe('e2e-production.cjs pinned Next Lockfile with the real native binding', () => {
  it('retires a real pinned lock object and leaves no exit listener or descriptor change', () => {
    expect(fs.existsSync(REAL_LOCKFILE), `missing pinned Next lockfile: ${REAL_LOCKFILE}`).toBe(true)
    const fixture = makeFixture({ realLockfile: true })
    const program = [
      "'use strict'",
      'process.umask(0o077)',
      "const fs = require('node:fs')",
      `const lockfile = require(${JSON.stringify(path.join(fixture.frontend, 'node_modules', 'next', 'dist', 'build', 'lockfile.js'))})`,
      `const real = require(${JSON.stringify(REAL_LOCKFILE)})`,
      "const before = process.listeners('exit')",
      "const original = Object.getOwnPropertyDescriptor(lockfile.Lockfile, 'acquireWithRetriesOrExit')",
      'let sentinelRan = false',
      "process.on('exit', () => { sentinelRan = true; fs.writeFileSync('sentinel.txt', 'exit') })",
      "const sentinel = process.listeners('exit')[process.listeners('exit').length - 1]",
      `const { runProduction } = require(${JSON.stringify(helperPath(fixture))})`,
      "runProduction('build').then(() => {",
      "  const after = process.listeners('exit')",
      "  const extra = after.filter((listener) => !before.includes(listener) && listener !== sentinel)",
      "  const current = Object.getOwnPropertyDescriptor(lockfile.Lockfile, 'acquireWithRetriesOrExit')",
      "  console.log('NATIVE:' + JSON.stringify({",
      '    sameClass: lockfile.Lockfile === real.Lockfile,',
      "    lockAbsent: !fs.existsSync('.next/lock'),",
      "    record: fs.existsSync('.next/e2e-production-context.json'),",
      '    extraExitListeners: extra.length,',
      '    sentinelRanEarly: sentinelRan,',
      '    descriptorRestored: current.value === original.value && current.writable === original.writable && current.enumerable === original.enumerable && current.configurable === original.configurable,',
      '  }))',
      "}).catch((error) => { console.error(error && error.message); process.exit(1) })",
    ].join('\n')
    const result = runExport(fixture, program)
    expect(result.status, result.stderr ?? '').toBe(0)
    const nativeLine = (result.stdout ?? '').split('\n').find((line) => line.startsWith('NATIVE:'))
    expect(nativeLine, result.stdout ?? '').toBeDefined()
    expect(JSON.parse((nativeLine as string).slice('NATIVE:'.length))).toEqual({
      sameClass: true,
      lockAbsent: true,
      record: true,
      extraExitListeners: 0,
      sentinelRanEarly: false,
      descriptorRestored: true,
    })
    const observed = lockEvents(fixture)
    const acquireLine = observed.find((line) => line.startsWith('lock:acquire:'))
    expect(acquireLine).toBeDefined()
    expect(JSON.parse((acquireLine as string).slice('lock:acquire:'.length))).toEqual({
      instance: true, native: true, wasm: false, nativeUnlock: true, mode: 0o600, size: 0, nlink: 1,
    })
    // Only the build stub's observation is recorded: the real pinned Lockfile
    // never emits fixture events, so a fixture-stub fallback would show up here.
    expect(observed).toHaveLength(1)
    expect(observed[0].startsWith('lock:acquire:')).toBe(true)
    // The sentinel only ran at process exit, after the build returned.
    expect(fs.existsSync(path.join(fixture.frontend, 'sentinel.txt'))).toBe(true)
    const start = runCli(fixture, ['start'])
    expect(start.status, start.stderr ?? '').toBe(0)
    expect(fs.readFileSync(fixture.serverLogPath, 'utf8')).toContain('"PORT":"3000"')
  })
})

describe('e2e-production.cjs build lock failure and integrity handling', () => {
  it('publishes nothing and lets pinned exit cleanup run when the build rejects after acquiring', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_LOCK_MODE: 'build-reject' })
    expectRefused(fixture, result)
    expect(buildEvents(fixture)).toHaveLength(1)
    const observed = lockEvents(fixture)
    expect(observed.filter((line) => line.startsWith('lock:acquire:'))).toHaveLength(1)
    expect(observed).not.toContain('lock:unlock')
    expect(observed).toContain('lock:exit-unlock')
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    expect(fs.existsSync(path.join(fixture.frontend, '.next', 'lock'))).toBe(false)
  })

  it('refuses when the pinned acquisition itself fails, before any record', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_LOCK_FAIL_ACQUIRE: '1' })
    expectRefused(fixture, result)
    expect(lockEvents(fixture)).toContain('lock:acquire-throw')
    expect(fs.existsSync(path.join(fixture.frontend, '.next', 'lock'))).toBe(false)
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
  })

  it('refuses a second, non-fixed target or non-fixed process name acquisition', () => {
    const second = makeFixture()
    const secondResult = runCli(second, ['build'], { E2E_TEST_LOCK_MODE: 'second-call' })
    expectRefused(second, secondResult)
    expect(lockEvents(second).filter((line) => line.startsWith('lock:acquire:'))).toHaveLength(1)
    expect(lockEvents(second)).not.toContain('lock:unlock')
    expect(lockEvents(second)).toContain('lock:exit-unlock')
    expect(fs.existsSync(contextRecord(second))).toBe(false)

    const wrongTarget = makeFixture()
    const wrongTargetResult = runCli(wrongTarget, ['build'], { E2E_TEST_LOCK_MODE: 'wrong-target' })
    expectRefused(wrongTarget, wrongTargetResult)
    expect(lockEvents(wrongTarget).filter((line) => line.startsWith('lock:acquire:'))).toHaveLength(0)
    expect(fs.existsSync(path.join(wrongTarget.frontend, '.next', 'other.lock'))).toBe(false)
    expect(fs.existsSync(contextRecord(wrongTarget))).toBe(false)

    const wrongName = makeFixture()
    const wrongNameResult = runCli(wrongName, ['build'], { E2E_TEST_LOCK_MODE: 'wrong-name' })
    expectRefused(wrongName, wrongNameResult)
    expect(lockEvents(wrongName).filter((line) => line.startsWith('lock:acquire:'))).toHaveLength(0)
    expect(fs.existsSync(contextRecord(wrongName))).toBe(false)
  })

  it('refuses to publish when the pinned build never acquired the lock', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_LOCK_MODE: 'no-lock' })
    expectRefused(fixture, result)
    expect(lockEvents(fixture)).toContain('lock:skipped')
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    // The artifacts exist but were never certified.
    expect(fs.existsSync(path.join(fixture.frontend, '.next', 'BUILD_ID'))).toBe(true)
  })

  it('does not retire or publish when the post-build handshake is revoked', () => {
    const fixture = makeFixture()
    writeGrant(fixture, fixture.runId, { refuse_after: 1 })
    const result = runCli(fixture, ['build'])
    expectRefused(fixture, result)
    const observed = lockEvents(fixture)
    expect(observed.filter((line) => line.startsWith('lock:acquire:'))).toHaveLength(1)
    expect(observed).not.toContain('lock:unlock')
    expect(observed).toContain('lock:exit-unlock')
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
  })

  it('refuses and does not unlock a lock that changed after acquisition', () => {
    for (const mode of ['modify-lock', 'replace-lock']) {
      const fixture = makeFixture()
      const result = runCli(fixture, ['build'], { E2E_TEST_LOCK_MODE: mode })
      expectRefused(fixture, result)
      expect(lockEvents(fixture)).not.toContain('lock:unlock')
      expect(lockEvents(fixture), mode).toContain('lock:exit-unlock')
      expect(fs.existsSync(contextRecord(fixture))).toBe(false)
      expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
    }
  })

  it('refuses when the pinned acquisition descriptor changes during the build', () => {
    const fixture = makeFixture()
    const result = runCli(fixture, ['build'], { E2E_TEST_LOCK_MODE: 'tamper-descriptor' })
    expectRefused(fixture, result)
    expect(lockEvents(fixture)).not.toContain('lock:unlock')
    expect(lockEvents(fixture)).toContain('lock:exit-unlock')
    expect(fs.existsSync(contextRecord(fixture))).toBe(false)
    expect(fs.existsSync(fixture.serverLogPath)).toBe(false)
  })

  it('refuses when the pinned unlock fails or leaves the lock behind', () => {
    const throwing = makeFixture()
    const failed = runCli(throwing, ['build'], { E2E_TEST_LOCK_FAIL_UNLOCK: '1' })
    expectRefused(throwing, failed)
    expect(lockEvents(throwing)).toContain('lock:unlock-throw')
    expect(lockEvents(throwing)).toContain('lock:exit-unlock')
    expect(fs.existsSync(path.join(throwing.frontend, '.next', 'lock'))).toBe(false)
    expect(fs.existsSync(contextRecord(throwing))).toBe(false)

    const keeping = makeFixture()
    const kept = runCli(keeping, ['build'], { E2E_TEST_LOCK_KEEP_FILE: '1' })
    expectRefused(keeping, kept)
    expect(lockEvents(keeping)).toContain('lock:unlock')
    expect(fs.existsSync(contextRecord(keeping))).toBe(false)
    // The helper never unlinks the lock itself; the provider's exit cleanup was
    // already detached by its own successful unlock.
    expect(fs.existsSync(path.join(keeping.frontend, '.next', 'lock'))).toBe(true)
  })
})

describe('e2e-production.cjs start digest coverage for lock and modes', () => {
  it('refuses a mode-only change to a verified file or directory', () => {
    const fileCase = builtFixture()
    const server = path.join(fileCase.frontend, '.next', 'standalone', 'server.js')
    // Toggle a permission so this is also a real change with umask 077.
    fs.chmodSync(server, (fs.statSync(server).mode & 0o777) ^ 0o040)
    const fileResult = runCli(fileCase, ['start'])
    expectRefused(fileCase, fileResult)
    expect(fs.existsSync(fileCase.serverLogPath)).toBe(false)

    const directoryCase = builtFixture()
    const chunks = path.join(directoryCase.frontend, '.next', 'static', 'chunks')
    fs.chmodSync(chunks, (fs.statSync(chunks).mode & 0o777) ^ 0o040)
    const directoryResult = runCli(directoryCase, ['start'])
    expectRefused(directoryCase, directoryResult)
    expect(fs.existsSync(directoryCase.serverLogPath)).toBe(false)
  })

  it('refuses a lock or any other output entry added after the build without removing it', () => {
    for (const relative of ['.next/lock', '.next/extra-output.json']) {
      const fixture = builtFixture()
      const added = path.join(fixture.frontend, relative)
      fs.writeFileSync(added, '', { mode: 0o600 })
      const result = runCli(fixture, ['start'])
      expectRefused(fixture, result)
      expect(fs.existsSync(fixture.serverLogPath), relative).toBe(false)
      expect(fs.existsSync(added), relative).toBe(true)
    }
  })
})

describe('test:e2e:p0 package alias', () => {
  it('stays a pure passthrough to the single owner command', () => {
    const manifest = JSON.parse(fs.readFileSync(path.join(FRONTEND, 'package.json'), 'utf8')) as {
      scripts: Record<string, string>
    }
    expect(manifest.scripts['test:e2e:p0']).toBe('npm run test:e2e --')
    // Isolated Python does not add the script directory to sys.path on its own.
    expect(manifest.scripts['test:e2e']).toBe(
      `python3 -I -B -c 'import runpy,sys; from pathlib import Path; scripts=Path("../scripts").resolve(); `
      + `sys.path.insert(0,str(scripts)); runpy.run_path(str(scripts/"e2e_control.py"),run_name="__main__")' run`,
    )
    const e2eScripts = Object.keys(manifest.scripts).filter((name) => name.startsWith('test:e2e'))
    expect(e2eScripts.sort()).toEqual(['test:e2e', 'test:e2e:p0'])
  })
})

function treeSnapshot(directory: string): Array<[string, string, number]> {
  const entries: Array<[string, string, number]> = []
  const walk = (current: string) => {
    for (const name of fs.readdirSync(current).sort()) {
      const target = path.join(current, name)
      const stat = fs.lstatSync(target)
      if (stat.isDirectory()) {
        walk(target)
      } else {
        entries.push([path.relative(directory, target), fs.readFileSync(target).toString('base64'), stat.mode])
      }
    }
  }
  walk(directory)
  return entries
}
