/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS is intentional: keep require-time cold and load fixed control/Next modules lazily. */
'use strict'

// Fixed, purpose-scoped production entry. Requiring this module is cold: no
// filesystem, grant, Next module, descriptor or process is touched until a verb.
// Output custody is cooperative, not a native-code/same-UID OS sandbox. The
// controller runs this in its owned child with stable namespace/FD custody.
const ERROR = 'E2E_CONTROL: invalid or changed frontend production context'
const NEXT_VERSION = '16.2.6'
const MAX_ENTRIES = 64_000
const MAX_DEPTH = 32
const MAX_FILE_BYTES = 268_435_456
const MAX_TREE_BYTES = 1_073_741_824
const MAX_JSON_BYTES = 16_777_216
const CHUNK_BYTES = 1_048_576
const RECORD = '.next/e2e-production-context.json'
const CONTEXT_KEYS = [
  'protocol', 'run_id', 'active', 'authorized_action', 'repo', 'root', 'storage',
  'queue', 'auth_bypass', 'metadata', 'fake_url', 'fake_port', 'fake_cases', 'python', 'node',
].sort()
const RECORD_KEYS = ['protocol', 'run_id', 'build_id', 'output_digest', 'static_digest'].sort()
let running = false

function requireCondition(value) {
  if (!value) throw new Error(ERROR)
}

function sameInfo(a, b) {
  return ['dev', 'ino', 'mode', 'uid', 'gid', 'nlink', 'size', 'mtimeNs', 'ctimeNs']
    .every((key) => a[key] === b[key])
}

function sameIdentity(a, b) {
  return a.dev === b.dev && a.ino === b.ino && (a.mode & 0o170000n) === (b.mode & 0o170000n)
}

function contextKey(grant) {
  requireCondition(grant && Object.keys(grant).sort().join(',') === CONTEXT_KEYS.join(','))
  return JSON.stringify(CONTEXT_KEYS.map((key) => grant[key]))
}

function validateGrant(grant, fs, path) {
  contextKey(grant)
  requireCondition(typeof process.getuid === 'function' && Number(process.versions.node.split('.')[0]) >= 24)
  requireCondition(process.env.E2E_START_BACKEND === '1' && grant.protocol === 2 && grant.active === true
    && grant.authorized_action === 'frontend-context' && grant.auth_bypass === '0'
    && grant.metadata === false && typeof grant.run_id === 'string' && /^[0-9a-f]{32}$/.test(grant.run_id))
  const root = path.join(fs.realpathSync('/tmp'), `math-agent-e2e-${grant.run_id}`)
  const frontend = path.join(root, 'frontend')
  requireCondition(grant.root === root && fs.realpathSync(root) === root
    && fs.realpathSync(frontend) === frontend && fs.realpathSync(process.cwd()) === frontend
    && path.resolve(__filename) === path.join(frontend, 'scripts', 'e2e-production.cjs'))
  requireCondition(typeof grant.node === 'string' && path.isAbsolute(grant.node)
    && fs.realpathSync(grant.node) === fs.realpathSync(process.execPath))
  const node = fs.statSync(grant.node, { bigint: true })
  const executing = fs.statSync(process.execPath, { bigint: true })
  requireCondition(node.isFile() && sameIdentity(node, executing))
  const rootInfo = fs.lstatSync(root, { bigint: true })
  const frontendInfo = fs.lstatSync(frontend, { bigint: true })
  const uid = BigInt(process.getuid())
  requireCondition(rootInfo.isDirectory() && rootInfo.uid === uid && (rootInfo.mode & 0o777n) === 0o700n
    && frontendInfo.isDirectory() && frontendInfo.uid === uid)
  return { root, frontend }
}

function makeFiles(root, frontend, fs, path, crypto) {
  const uid = BigInt(process.getuid())
  requireCondition(Number.isInteger(fs.constants.O_NOFOLLOW) && Number.isInteger(fs.constants.O_NONBLOCK)
    && Number.isInteger(fs.constants.O_DIRECTORY))
  const readFlags = fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK
  const directoryFlags = readFlags | fs.constants.O_DIRECTORY
  const held = []

  function acquire(file, flags, mode) {
    const fd = fs.openSync(file, flags, mode)
    // Acquisition provenance is recorded before the first fallible fstat. The
    // controlled child owns this short bootstrap and the final proof-to-close.
    const record = { fd, info: null }
    held.push(record)
    try {
      record.info = fs.fstatSync(fd, { bigint: true })
      return record
    } catch {
      // makeFiles may not have returned its pool yet. The provisional record
      // still owns this acquisition under the stable bootstrap contract.
      try { release(record) } catch { /* unknown custody is never blindly closed */ }
      throw new Error(ERROR)
    }
  }

  function release(record) {
    const index = held.indexOf(record)
    requireCondition(index !== -1)
    held.splice(index, 1)
    if (record.info !== null) {
      requireCondition(sameIdentity(fs.fstatSync(record.fd, { bigint: true }), record.info))
    }
    fs.closeSync(record.fd)
  }

  let rootFD
  let frontendFD
  try {
    rootFD = acquire(root, directoryFlags)
    frontendFD = acquire(frontend, directoryFlags)
    requireCondition(rootFD.info.isDirectory() && rootFD.info.uid === uid
      && (rootFD.info.mode & 0o777n) === 0o700n
      && frontendFD.info.isDirectory() && frontendFD.info.uid === uid)
  } catch {
    // Initialization can fail before the caller receives this pool. Retire all
    // proven acquisitions here, without touching a replaced/unknown slot.
    try { close() } catch { /* preserve unknown descriptors for process exit */ }
    throw new Error(ERROR)
  }
  const rootInfo = rootFD.info
  const frontendInfo = frontendFD.info

  function checkAnchors() {
    const currentRoot = fs.lstatSync(root, { bigint: true })
    const currentFrontend = fs.lstatSync(frontend, { bigint: true })
    requireCondition(sameIdentity(fs.fstatSync(rootFD.fd, { bigint: true }), rootInfo)
      && sameIdentity(currentRoot, rootInfo)
      && sameIdentity(fs.fstatSync(frontendFD.fd, { bigint: true }), frontendInfo)
      && sameIdentity(currentFrontend, frontendInfo)
      && currentRoot.uid === uid && (currentRoot.mode & 0o777n) === 0o700n
      && currentFrontend.uid === uid)
  }

  function absolute(relative) {
    requireCondition(typeof relative === 'string' && !relative.includes('\0')
      && !path.isAbsolute(relative) && !path.win32.isAbsolute(relative))
    const target = path.resolve(frontend, relative)
    const contained = path.relative(frontend, target)
    requireCondition(contained === '' || (!contained.startsWith(`..${path.sep}`) && contained !== '..'
      && !path.isAbsolute(contained)))
    return target
  }

  function inspect(relative, kind) {
    checkAnchors()
    const target = absolute(relative)
    const components = path.relative(frontend, target).split(path.sep).filter(Boolean)
    requireCondition(components.length <= MAX_DEPTH)
    let current = frontend
    let info = fs.lstatSync(current, { bigint: true })
    const parents = []
    for (const name of components) {
      requireCondition(info.isDirectory() && info.uid === uid)
      parents.push([current, info])
      current = path.join(current, name)
      info = fs.lstatSync(current, { bigint: true })
      requireCondition(info.uid === uid && !info.isSymbolicLink())
    }
    requireCondition(info.uid === uid && !info.isSymbolicLink())
    if (kind === 'file') requireCondition(info.isFile() && info.nlink === 1n
      && info.size >= 0n && info.size <= BigInt(MAX_FILE_BYTES))
    if (kind === 'directory') requireCondition(info.isDirectory())
    return { target, info, parents }
  }

  function unchanged(entry) {
    checkAnchors()
    requireCondition(sameInfo(fs.lstatSync(entry.target, { bigint: true }), entry.info))
    for (const [parent, info] of entry.parents) {
      requireCondition(sameInfo(fs.lstatSync(parent, { bigint: true }), info))
    }
  }

  function absent(relative) {
    const target = absolute(relative)
    const parent = inspect(path.relative(frontend, path.dirname(target)), 'directory')
    try {
      fs.lstatSync(target, { bigint: true })
    } catch (error) {
      requireCondition(error && error.code === 'ENOENT')
      unchanged(parent)
      return
    }
    requireCondition(false)
  }

  function read(relative, limit = MAX_FILE_BYTES, collect = false) {
    requireCondition(Number.isSafeInteger(limit) && limit >= 0 && limit <= MAX_FILE_BYTES)
    const entry = inspect(relative, 'file')
    requireCondition(entry.info.size <= BigInt(limit))
    const source = acquire(entry.target, readFlags)
    try {
      requireCondition(sameInfo(source.info, entry.info))
      const hash = crypto.createHash('sha256')
      const size = Number(entry.info.size)
      const buffer = Buffer.alloc(Math.max(1, Math.min(CHUNK_BYTES, size)))
      const chunks = []
      let offset = 0
      while (offset < size) {
        const length = fs.readSync(source.fd, buffer, 0, Math.min(buffer.length, size - offset), offset)
        requireCondition(length > 0)
        hash.update(buffer.subarray(0, length))
        if (collect) chunks.push(Buffer.from(buffer.subarray(0, length)))
        offset += length
      }
      requireCondition(fs.readSync(source.fd, buffer, 0, 1, size) === 0
        && sameInfo(fs.fstatSync(source.fd, { bigint: true }), entry.info))
      unchanged(entry)
      return { info: entry.info, digest: hash.digest('hex'), bytes: collect ? Buffer.concat(chunks, size) : null }
    } finally {
      release(source)
    }
  }

  function json(relative) {
    const file = read(relative, MAX_JSON_BYTES, true)
    return { value: JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(file.bytes)), info: file.info }
  }

  function text(relative, limit = 4096) {
    return new TextDecoder('utf-8', { fatal: true }).decode(read(relative, limit, true).bytes)
  }

  function tree(relative, ignore = null) {
    const entries = []
    let count = 0
    let total = 0
    function visit(current, depth) {
      requireCondition(depth <= MAX_DEPTH && ++count <= MAX_ENTRIES)
      const directory = inspect(current, 'directory')
      const names = []
      const remaining = MAX_ENTRIES - count
      // Node also buffers Dir entries internally. Keep that buffer fixed rather
      // than materializing every name before applying the remaining tree budget.
      const handle = fs.opendirSync(directory.target, { bufferSize: 1 })
      try {
        unchanged(directory)
        let entry
        while ((entry = handle.readSync()) !== null) {
          requireCondition(names.length < remaining)
          names.push(entry.name)
        }
        unchanged(directory)
      } finally {
        handle.closeSync()
      }
      names.sort()
      for (const name of names) {
        requireCondition(name !== '.' && name !== '..' && !name.includes(path.sep) && !name.includes('\0'))
        const child = path.join(current, name)
        if (child === ignore) continue
        const entry = inspect(child)
        const local = path.relative(absolute(relative), entry.target)
        if (entry.info.isDirectory()) {
          entries.push({ relative: local, kind: 'directory', mode: Number(entry.info.mode & 0o777n) })
          visit(child, depth + 1)
        } else {
          requireCondition(entry.info.isFile() && ++count <= MAX_ENTRIES)
          const file = read(child)
          total += Number(file.info.size)
          requireCondition(total <= MAX_TREE_BYTES)
          entries.push({ relative: local, kind: 'file', mode: Number(file.info.mode & 0o777n),
            size: Number(file.info.size), digest: file.digest })
        }
      }
      unchanged(directory)
    }
    visit(relative, 0)
    return entries.sort((a, b) => a.relative < b.relative ? -1 : a.relative > b.relative ? 1 : 0)
  }

  function treeDigest(entries, includeModes = true) {
    const hash = crypto.createHash('sha256')
    for (const entry of entries) {
      hash.update(JSON.stringify([entry.relative, entry.kind, includeModes ? entry.mode : null,
        entry.size ?? null, entry.digest ?? null]) + '\n')
    }
    return hash.digest('hex')
  }

  function makeDirectory(relative) {
    absent(relative)
    const target = absolute(relative)
    const parentRelative = path.relative(frontend, path.dirname(target))
    const parent = inspect(parentRelative, 'directory')
    fs.mkdirSync(target, { mode: 0o700 })
    const created = inspect(relative, 'directory')
    requireCondition((created.info.mode & 0o777n) === 0o700n
      && sameIdentity(fs.lstatSync(parent.target, { bigint: true }), parent.info))
    return created
  }

  function copyFile(sourceRelative, destinationRelative) {
    const sourceEntry = inspect(sourceRelative, 'file')
    absent(destinationRelative)
    const parent = inspect(path.dirname(destinationRelative), 'directory')
    const source = acquire(sourceEntry.target, readFlags)
    try {
      requireCondition(sameInfo(source.info, sourceEntry.info))
      const destination = acquire(absolute(destinationRelative), fs.constants.O_RDWR | fs.constants.O_CREAT
        | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK, 0o600)
      try {
        requireCondition(destination.info.isFile() && destination.info.uid === uid && destination.info.nlink === 1n
          && !sameIdentity(sourceEntry.info, destination.info))
        const buffer = Buffer.alloc(CHUNK_BYTES)
        const hash = crypto.createHash('sha256')
        const size = Number(sourceEntry.info.size)
        let offset = 0
        while (offset < size) {
          const length = fs.readSync(source.fd, buffer, 0, Math.min(buffer.length, size - offset), offset)
          requireCondition(length > 0)
          hash.update(buffer.subarray(0, length))
          let written = 0
          while (written < length) {
            const next = fs.writeSync(destination.fd, buffer, written, length - written, offset + written)
            requireCondition(next > 0)
            written += next
          }
          offset += length
        }
        requireCondition(fs.readSync(source.fd, buffer, 0, 1, size) === 0
          && sameInfo(fs.fstatSync(source.fd, { bigint: true }), sourceEntry.info))
        fs.fchmodSync(destination.fd, Number(sourceEntry.info.mode & 0o777n))
        fs.fsyncSync(destination.fd)
        const final = fs.fstatSync(destination.fd, { bigint: true })
        requireCondition(sameIdentity(final, destination.info) && final.size === sourceEntry.info.size
          && final.uid === uid && final.nlink === 1n
          && sameIdentity(fs.lstatSync(parent.target, { bigint: true }), parent.info))
        unchanged(sourceEntry)
        const copied = read(destinationRelative)
        requireCondition(copied.digest === hash.digest('hex') && sameIdentity(copied.info, final))
      } finally {
        release(destination)
      }
    } finally {
      release(source)
    }
  }

  function copyStatic() {
    const source = '.next/static'
    const destination = '.next/standalone/.next/static'
    const manifest = tree(source)
    makeDirectory(destination)
    for (const entry of manifest) {
      const from = path.join(source, entry.relative)
      const to = path.join(destination, entry.relative)
      if (entry.kind === 'directory') makeDirectory(to)
      else copyFile(from, to)
    }
    const afterSource = tree(source)
    const afterDestination = tree(destination)
    requireCondition(treeDigest(manifest, false) === treeDigest(afterSource, false)
      && treeDigest(afterSource, false) === treeDigest(afterDestination, false))
  }

  function writeRecord(value) {
    absent(RECORD)
    const bytes = Buffer.from(JSON.stringify(value) + '\n', 'utf8')
    requireCondition(bytes.length <= MAX_JSON_BYTES)
    const destination = acquire(absolute(RECORD), fs.constants.O_WRONLY | fs.constants.O_CREAT
      | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK, 0o600)
    try {
      requireCondition(destination.info.isFile() && destination.info.uid === uid && destination.info.nlink === 1n)
      let offset = 0
      while (offset < bytes.length) {
        const length = fs.writeSync(destination.fd, bytes, offset, bytes.length - offset, offset)
        requireCondition(length > 0)
        offset += length
      }
      fs.fsyncSync(destination.fd)
      const stored = json(RECORD)
      requireCondition((stored.info.mode & 0o777n) === 0o600n
        && sameIdentity(stored.info, destination.info) && JSON.stringify(stored.value) === JSON.stringify(value))
    } finally {
      release(destination)
    }
  }

  function close() {
    let failure = false
    for (const record of [...held].reverse()) {
      try { release(record) } catch { failure = true }
    }
    requireCondition(!failure)
  }

  return { absolute, inspect, checkAnchors, absent, read, json, text, tree, treeDigest, copyStatic, writeRecord, close }
}

function inspectArtifacts(files, copy) {
  files.inspect('.next', 'directory')
  files.absent('public')
  files.absent('.next/standalone/public')
  const manifest = files.json('.next/required-server-files.json').value
  requireCondition(manifest && manifest.relativeAppDir === '')
  const buildId = files.text('.next/BUILD_ID').trim()
  requireCondition(buildId.length > 0 && buildId.length <= 4096
    && files.text('.next/standalone/.next/BUILD_ID').trim() === buildId)
  const next = files.json('.next/standalone/node_modules/next/package.json').value
  requireCondition(next && next.name === 'next' && next.version === NEXT_VERSION)
  files.inspect('.next/standalone/server.js', 'file')
  const initial = files.tree('.next', RECORD)
  let traceEntries = 0
  for (const entry of initial) {
    if (entry.kind !== 'file' || !entry.relative.endsWith('.nft.json')) continue
    const relative = require('node:path').join('.next', entry.relative)
    const trace = files.json(relative).value
    requireCondition(trace && Array.isArray(trace.files) && trace.files.length <= MAX_ENTRIES)
    for (const item of trace.files) {
      requireCondition(++traceEntries <= MAX_ENTRIES && typeof item === 'string'
        && Buffer.byteLength(item, 'utf8') <= 4096 && !item.includes('\0')
        && !require('node:path').isAbsolute(item) && !require('node:path').win32.isAbsolute(item))
      files.inspect(require('node:path').join(require('node:path').dirname(relative), item), 'file')
    }
  }
  requireCondition(traceEntries > 0)
  if (copy) files.copyStatic()
  const sourceStatic = files.tree('.next/static')
  const standaloneStatic = files.tree('.next/standalone/.next/static')
  const staticDigest = files.treeDigest(sourceStatic, false)
  requireCondition(sourceStatic.some((entry) => entry.kind === 'file')
    && staticDigest === files.treeDigest(standaloneStatic, false))
  return { buildId, staticDigest, outputDigest: files.treeDigest(files.tree('.next', RECORD)),
    server: files.absolute('.next/standalone/server.js') }
}

async function buildAndRetireLock(files, Lockfile, build, frontend, bundler, reauthenticate) {
  // Pinned Next keeps this build lock until process exit. Capture the actual
  // object returned by its unchanged acquisition, then retire it before either
  // output snapshot. Never omit a lock entry or run unrelated exit listeners.
  const descriptor = Object.getOwnPropertyDescriptor(Lockfile, 'acquireWithRetriesOrExit')
  const unlock = Lockfile.prototype.unlock
  requireCondition(descriptor && typeof descriptor.value === 'function' && descriptor.writable === true
    && typeof unlock === 'function')
  const acquire = descriptor.value
  const target = files.absolute('.next/lock')
  let attempted = false
  let ownedLock
  let acquiredEntry
  const capture = async function (...args) {
    requireCondition(this === Lockfile && !attempted && args.length === 2
      && args[0] === target && args[1] === 'next build')
    attempted = true
    const lock = await acquire.apply(this, args)
    requireCondition(lock instanceof Lockfile && lock.unlock === unlock)
    // Keep Next's original exit cleanup on any failed build. No new record or
    // marker is written on those paths, and only a successful build retires it.
    ownedLock = lock
    acquiredEntry = files.inspect('.next/lock', 'file')
    return lock
  }
  Object.defineProperty(Lockfile, 'acquireWithRetriesOrExit', { ...descriptor, value: capture })
  try {
    await build(frontend, false, false, false, false, false, false, bundler)
  } finally {
    const current = Object.getOwnPropertyDescriptor(Lockfile, 'acquireWithRetriesOrExit')
    requireCondition(current && current.value === capture && current.writable === descriptor.writable
      && current.configurable === descriptor.configurable && current.enumerable === descriptor.enumerable)
    Object.defineProperty(Lockfile, 'acquireWithRetriesOrExit', descriptor)
  }
  reauthenticate()
  requireCondition(attempted && ownedLock && acquiredEntry)
  const currentEntry = files.inspect('.next/lock', 'file')
  requireCondition(sameInfo(currentEntry.info, acquiredEntry.info)
    && currentEntry.parents.length === acquiredEntry.parents.length
    && currentEntry.parents.every(([name, info], index) => name === acquiredEntry.parents[index][0]
      && sameIdentity(info, acquiredEntry.parents[index][1])))
  await unlock.call(ownedLock)
  files.absent('.next/lock')
}

async function runProduction(mode) {
  requireCondition(mode === 'build' || mode === 'start')
  requireCondition(!running)
  running = true
  let files
  try {
    // The only grant supplier is the same live frontend control module used by
    // Playwright. No argv/environment-selectable supplier or injection seam.
    const { requireControlledE2E } = require('../tests/e2e/control.ts')
    const grant = requireControlledE2E()
    const fs = require('node:fs')
    const path = require('node:path')
    const crypto = require('node:crypto')
    const { pathToFileURL } = require('node:url')
    const owned = validateGrant(grant, fs, path)
    const originalContext = contextKey(grant)
    files = makeFiles(owned.root, owned.frontend, fs, path, crypto)
    files.inspect('scripts/e2e-production.cjs', 'file')
    files.inspect('tests/e2e/control.ts', 'file')
    process.env.NODE_ENV = 'production'

    function reauthenticate() {
      const current = requireControlledE2E()
      const again = validateGrant(current, fs, path)
      requireCondition(contextKey(current) === originalContext && again.root === owned.root
        && again.frontend === owned.frontend)
      files.checkAnchors()
    }

    if (mode === 'build') {
      files.absent('.next')
      files.absent('public')
      const nextPackage = files.json('node_modules/next/package.json').value
      requireCondition(nextPackage && nextPackage.name === 'next' && nextPackage.version === NEXT_VERSION)
      const fixedEntries = [
        'node_modules/next/dist/server/config.js', 'node_modules/next/dist/shared/lib/constants.js',
        'node_modules/next/dist/lib/bundler.js', 'node_modules/next/dist/build/index.js',
        'node_modules/next/dist/build/lockfile.js',
      ]
      for (const entry of fixedEntries) files.inspect(entry, 'file')
      const loadConfig = require(files.absolute(fixedEntries[0])).default
      const { PHASE_PRODUCTION_BUILD } = require(files.absolute(fixedEntries[1]))
      const { Bundler } = require(files.absolute(fixedEntries[2]))
      const build = require(files.absolute(fixedEntries[3])).default
      const { Lockfile } = require(files.absolute(fixedEntries[4]))
      requireCondition(typeof loadConfig === 'function' && typeof build === 'function'
        && typeof Lockfile === 'function' && Bundler && Bundler.Webpack !== undefined
        && PHASE_PRODUCTION_BUILD !== undefined)
      const config = await loadConfig(PHASE_PRODUCTION_BUILD, owned.frontend, {
        bundler: Bundler.Webpack, reactProductionProfiling: false, debugPrerender: false, silent: true,
      })
      requireCondition(config && config.output === 'standalone' && config.distDir === '.next'
        && config.outputFileTracingRoot === owned.frontend
        && fs.realpathSync(config.outputFileTracingRoot) === owned.frontend)
      files.checkAnchors()
      files.absent('.next')
      await buildAndRetireLock(files, Lockfile, build, owned.frontend, Bundler.Webpack, reauthenticate)
      const copied = inspectArtifacts(files, true)
      files.inspect('scripts/assert-client-bundle.mjs', 'file')
      files.inspect('scripts/client-bundle-markers.mjs', 'file')
      await import(pathToFileURL(files.absolute('scripts/assert-client-bundle.mjs')).href)
      reauthenticate()
      const final = inspectArtifacts(files, false)
      requireCondition(final.outputDigest === copied.outputDigest && final.staticDigest === copied.staticDigest
        && final.buildId === copied.buildId)
      files.writeRecord({ protocol: 1, run_id: grant.run_id, build_id: final.buildId,
        output_digest: final.outputDigest, static_digest: final.staticDigest })
      files.close()
      files = null
      process.stdout.write(`E2E_FRONTEND_PRODUCTION_BUILD_OK:${grant.run_id}\n`)
    } else {
      const record = files.json(RECORD)
      requireCondition((record.info.mode & 0o777n) === 0o600n && record.value
        && Object.keys(record.value).sort().join(',') === RECORD_KEYS.join(',')
        && record.value.protocol === 1 && record.value.run_id === grant.run_id
        && typeof record.value.build_id === 'string'
        && /^[0-9a-f]{64}$/.test(record.value.output_digest)
        && /^[0-9a-f]{64}$/.test(record.value.static_digest))
      const output = inspectArtifacts(files, false)
      requireCondition(output.buildId === record.value.build_id
        && output.outputDigest === record.value.output_digest && output.staticDigest === record.value.static_digest)
      reauthenticate()
      const final = inspectArtifacts(files, false)
      requireCondition(final.outputDigest === output.outputDigest && final.staticDigest === output.staticDigest
        && final.buildId === output.buildId)
      process.env.HOSTNAME = '127.0.0.1'
      process.env.PORT = '3000'
      // This is the unchanged pinned Next standalone template. It sets production
      // NODE_ENV itself and calls startServer with allowRetry:false; no next start,
      // child server, port argument, regenerated template or fallback is used.
      require(final.server)
    }
  } catch {
    throw new Error(ERROR)
  } finally {
    running = false
    if (files) {
      try { files.close() } catch { throw new Error(ERROR) }
    }
  }
}

module.exports = { runProduction }

if (require.main === module) {
  const args = process.argv.slice(2)
  if (args.length !== 1 || (args[0] !== 'build' && args[0] !== 'start')) {
    process.stderr.write(ERROR + '\n')
    process.exitCode = 1
  } else {
    runProduction(args[0]).catch(() => {
      process.stderr.write(ERROR + '\n')
      process.exitCode = 1
    })
  }
}