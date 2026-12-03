// 模块职责：前端单元测试，验证固定来源读取器（tests/e2e/import-source-fixture.ts）
// 只接受已握手、受控且未被替换的两个文件，并在任何失败时给出固定错误。
//
// 说明：这里构造的 storage/run_id/fake_cases 是测试夹具，不是真实 controller
// 授权；读取器本身也不签发或校验 owner 权威。测试只覆盖文件身份、字节完整性、
// 清单协议和描述符生命周期。
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { readImportSource } from '../e2e/import-source-fixture'

const RUN_ID = 'a'.repeat(32)
const SOURCE_NAME = 'import-source.pdf'
const MANIFEST_NAME = 'import-source.json'
const ERROR = 'E2E_IMPORT_SOURCE: invalid or changed owned source context'
const MAX_PDF_BYTES = 2 * 1024 * 1024
const MAX_MANIFEST_BYTES = 1024
const DEFAULT_PDF = Buffer.from('%PDF-1.7\n% offline fixture\n%%EOF\n')

const temporaryDirectories: string[] = []

function makeStorage(): string {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()), 'mathagent-source-')))
  fs.chmodSync(base, 0o700)
  temporaryDirectories.push(base)
  return base
}

function makeDirectory(): string {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()), 'mathagent-source-side-')))
  fs.chmodSync(base, 0o700)
  temporaryDirectories.push(base)
  return base
}

interface ManifestOverrides {
  [key: string]: unknown
}

interface FixtureOptions {
  pdf?: Buffer
  manifest?: ManifestOverrides
  manifestRaw?: Buffer
  pdfMode?: number
  manifestMode?: number
}

function manifestFor(pdf: Buffer, overrides: ManifestOverrides = {}): Record<string, unknown> {
  return {
    protocol: 1,
    run_id: RUN_ID,
    filename: SOURCE_NAME,
    media_type: 'application/pdf',
    size_bytes: pdf.length,
    sha256: createHash('sha256').update(pdf).digest('hex'),
    ...overrides,
  }
}

function writeFixture(storage: string, options: FixtureOptions = {}): {
  pdf: Buffer; manifest: Record<string, unknown>; manifestRaw: Buffer
} {
  const pdf = options.pdf ?? DEFAULT_PDF
  const manifest = options.manifest ?? manifestFor(pdf)
  const manifestRaw = options.manifestRaw ?? Buffer.from(JSON.stringify(manifest))
  fs.writeFileSync(path.join(storage, SOURCE_NAME), pdf)
  fs.writeFileSync(path.join(storage, MANIFEST_NAME), manifestRaw)
  fs.chmodSync(path.join(storage, SOURCE_NAME), options.pdfMode ?? 0o600)
  fs.chmodSync(path.join(storage, MANIFEST_NAME), options.manifestMode ?? 0o600)
  return { pdf, manifest, manifestRaw }
}

function read(storage: string, overrides: { run_id?: unknown; fake_cases?: unknown } = {}) {
  return readImportSource({
    run_id: (overrides.run_id ?? RUN_ID) as string,
    storage,
    fake_cases: (overrides.fake_cases ?? 'import_pipeline') as string,
  })
}

function expectInvalid(action: () => unknown): void {
  let thrown: unknown
  try {
    action()
  } catch (error) {
    thrown = error
  }
  expect(thrown).toBeInstanceOf(Error)
  expect((thrown as Error).message).toBe(ERROR)
  // 固定错误不得泄露路径、内容或底层文件系统错误。
  expect((thrown as Error).message).not.toContain('/')
}

function trackDescriptors(): { opened: number[]; closed: number[] } {
  const opened: number[] = []
  const closed: number[] = []
  const realOpen = fs.openSync as (file: fs.PathLike, flags: fs.OpenMode, mode?: fs.Mode) => number
  const realClose = fs.closeSync as (fd: number) => void
  vi.spyOn(fs, 'openSync').mockImplementation((((file: fs.PathLike, flags: fs.OpenMode, mode?: fs.Mode) => {
    const fd = realOpen(file, flags, mode)
    opened.push(fd)
    return fd
  }) as unknown) as typeof fs.openSync)
  vi.spyOn(fs, 'closeSync').mockImplementation((((fd: number) => {
    realClose(fd)
    closed.push(fd)
  }) as unknown) as typeof fs.closeSync)
  return { opened, closed }
}

function expectAllClosed(opened: number[], closed: number[]): void {
  expect(opened.length).toBeGreaterThan(0)
  expect([...closed].sort((a, b) => a - b)).toEqual([...opened].sort((a, b) => a - b))
}

afterEach(() => {
  vi.restoreAllMocks()
  for (const directory of temporaryDirectories.splice(0)) {
    fs.rmSync(directory, { recursive: true, force: true })
  }
})

describe('readImportSource success path', () => {
  it('returns frozen in-memory bytes for a valid owned pair', () => {
    const storage = makeStorage()
    const { pdf } = writeFixture(storage)
    const payload = read(storage)

    expect(payload.name).toBe(SOURCE_NAME)
    expect(payload.mimeType).toBe('application/pdf')
    expect(Buffer.isBuffer(payload.buffer)).toBe(true)
    expect(payload.buffer.equals(pdf)).toBe(true)
    expect(Object.isFrozen(payload)).toBe(true)
    expect(Object.keys(payload)).toEqual(['name', 'mimeType'])
    expect(Object.getOwnPropertyDescriptor(payload, 'buffer')?.enumerable).toBe(false)
    // 内存副本：与磁盘文件不再共享 fd/路径。
    expect(payload.buffer).not.toBe(pdf)
  })

  it('keeps both file descriptors open until parsing and closes all of them', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const { opened, closed } = trackDescriptors()
    const realParse = JSON.parse
    let heldDuringParse = -1
    vi.spyOn(JSON, 'parse').mockImplementation(((text: string, reviver?: (key: string, value: unknown) => unknown) => {
      heldDuringParse = opened.length - closed.length
      return realParse(text, reviver as never)
    }) as typeof JSON.parse)

    read(storage)

    expect(heldDuringParse).toBe(3) // directory + manifest + pdf
    expect(opened).toHaveLength(3)
    expectAllClosed(opened, closed)
  })

  it('closes every descriptor when the manifest is rejected after both files were read', () => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    writeFixture(storage, { pdf, manifestRaw: Buffer.from('{not-json') })
    const { opened, closed } = trackDescriptors()

    expectInvalid(() => read(storage))

    expect(opened).toHaveLength(3)
    expectAllClosed(opened, closed)
  })

  it('accepts a manifest padded with JSON whitespace to the exact 1024-byte limit', () => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    const base = Buffer.from(JSON.stringify(manifestFor(pdf)))
    const manifestRaw = Buffer.concat([base, Buffer.alloc(MAX_MANIFEST_BYTES - base.length, 0x20)])
    writeFixture(storage, { pdf, manifestRaw })

    expect(read(storage).buffer.equals(pdf)).toBe(true)
  })

  it('accepts a PDF of exactly 2 MiB', () => {
    const storage = makeStorage()
    const pdf = Buffer.concat([
      Buffer.from('%PDF-'),
      Buffer.alloc(MAX_PDF_BYTES - 10),
      Buffer.from('%%EOF'),
    ])
    writeFixture(storage, { pdf })

    expect(read(storage).buffer.equals(pdf)).toBe(true)
  })

  it('accepts ASCII whitespace after the EOF marker', () => {
    const storage = makeStorage()
    const pdf = Buffer.concat([Buffer.from('%PDF-1.7\n'), Buffer.from('%%EOF'), Buffer.from(' \t\r\n')])
    writeFixture(storage, { pdf })

    expect(read(storage).buffer.equals(pdf)).toBe(true)
  })
})

describe('readImportSource context validation', () => {
  it('rejects a wrong fake_cases marker before touching the filesystem', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const { opened } = trackDescriptors()

    expectInvalid(() => read(storage, { fake_cases: 'import' }))
    expect(opened).toHaveLength(0)
  })

  it.each([
    ['uppercase run id', 'A'.repeat(32)],
    ['short run id', 'a'.repeat(31)],
    ['non-hex run id', 'g'.repeat(32)],
    ['non-string run id', 42],
  ])('rejects a %s', (_label, runId) => {
    const storage = makeStorage()
    writeFixture(storage)

    expectInvalid(() => read(storage, { run_id: runId }))
  })

  it('rejects a relative storage path', () => {
    expectInvalid(() => read('relative/storage'))
  })

  it('rejects a missing storage directory', () => {
    const storage = path.join(makeDirectory(), 'missing')
    expectInvalid(() => read(storage))
  })

  it('rejects a storage path that is a symlink to an otherwise valid directory', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const link = path.join(makeDirectory(), 'storage-link')
    fs.symlinkSync(storage, link, 'dir')

    expectInvalid(() => read(link))
  })

  it('rejects storage that is not owned with mode 0700', () => {
    const storage = makeStorage()
    writeFixture(storage)
    fs.chmodSync(storage, 0o755)

    expectInvalid(() => read(storage))
  })

  it('rejects a storage directory whose observed uid does not match the process', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const uid = process.getuid?.() ?? 0
    vi.spyOn(process, 'getuid').mockReturnValue(uid + 1)

    expectInvalid(() => read(storage))
  })
})

describe('readImportSource file identity', () => {
  it('rejects a manifest with mode 0644', () => {
    const storage = makeStorage()
    writeFixture(storage, { manifestMode: 0o644 })

    expectInvalid(() => read(storage))
  })

  it('rejects a PDF with mode 0644', () => {
    const storage = makeStorage()
    writeFixture(storage, { pdfMode: 0o644 })

    expectInvalid(() => read(storage))
  })

  it('rejects a hard-linked PDF', () => {
    const storage = makeStorage()
    writeFixture(storage)
    fs.linkSync(path.join(storage, SOURCE_NAME), path.join(storage, 'import-source.old'))

    expectInvalid(() => read(storage))
  })

  it('rejects a symlinked manifest without following it', () => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    writeFixture(storage, { pdf })
    const outside = makeDirectory()
    const target = path.join(outside, 'manifest.json')
    fs.writeFileSync(target, JSON.stringify(manifestFor(pdf)))
    fs.chmodSync(target, 0o600)
    fs.rmSync(path.join(storage, MANIFEST_NAME))
    fs.symlinkSync(target, path.join(storage, MANIFEST_NAME))

    expectInvalid(() => read(storage))
  })

  it('rejects a source file replaced after it was opened', () => {
    const storage = makeStorage()
    const pdf = Buffer.concat([Buffer.from('%PDF-'), Buffer.alloc(4096, 0x41), Buffer.from('%%EOF')])
    writeFixture(storage, { pdf })
    const realStat = fs.fstatSync as (fd: number, options?: fs.StatSyncOptions) => fs.Stats | fs.BigIntStats
    let replaced = false
    vi.spyOn(fs, 'fstatSync').mockImplementation(((fd: number, options?: fs.StatSyncOptions) => {
      const info = realStat(fd, options) as fs.BigIntStats
      if (!replaced && options?.bigint && info.isFile() && info.size > BigInt(1024)) {
        replaced = true
        const current = fs.readFileSync(path.join(storage, SOURCE_NAME))
        fs.renameSync(path.join(storage, SOURCE_NAME), path.join(storage, 'import-source.old'))
        fs.writeFileSync(path.join(storage, SOURCE_NAME), current)
        fs.chmodSync(path.join(storage, SOURCE_NAME), 0o600)
      }
      return info
    }) as typeof fs.fstatSync)

    expectInvalid(() => read(storage))
    expect(replaced).toBe(true)
  })

  it('rejects a source file whose bytes grow after it was opened', () => {
    const storage = makeStorage()
    const pdf = Buffer.concat([Buffer.from('%PDF-'), Buffer.alloc(4096, 0x41), Buffer.from('%%EOF')])
    writeFixture(storage, { pdf })
    const realRead = fs.readSync as (
      fd: number, buffer: NodeJS.ArrayBufferView, offset: number, length: number, position: number | null,
    ) => number
    let mutated = false
    vi.spyOn(fs, 'readSync').mockImplementation(((
      fd: number, buffer: NodeJS.ArrayBufferView, offset: number, length: number, position: number | null,
    ) => {
      const count = realRead(fd, buffer, offset, length, position)
      if (!mutated && Number(fs.fstatSync(fd, { bigint: true }).size) > 1024) {
        mutated = true
        fs.appendFileSync(path.join(storage, SOURCE_NAME), 'x')
      }
      return count
    }) as unknown as typeof fs.readSync)

    expectInvalid(() => read(storage))
    expect(mutated).toBe(true)
  })

  it('rejects a source file whose mtime changes after it was opened', () => {
    const storage = makeStorage()
    const pdf = Buffer.concat([Buffer.from('%PDF-'), Buffer.alloc(4096, 0x41), Buffer.from('%%EOF')])
    writeFixture(storage, { pdf })
    const realRead = fs.readSync as (
      fd: number, buffer: NodeJS.ArrayBufferView, offset: number, length: number, position: number | null,
    ) => number
    let mutated = false
    vi.spyOn(fs, 'readSync').mockImplementation(((
      fd: number, buffer: NodeJS.ArrayBufferView, offset: number, length: number, position: number | null,
    ) => {
      const count = realRead(fd, buffer, offset, length, position)
      if (!mutated && Number(fs.fstatSync(fd, { bigint: true }).size) > 1024) {
        mutated = true
        fs.utimesSync(path.join(storage, SOURCE_NAME), new Date(2000, 0, 1), new Date(2000, 0, 1))
      }
      return count
    }) as unknown as typeof fs.readSync)

    expectInvalid(() => read(storage))
    expect(mutated).toBe(true)
  })

  it('rejects a manifest changed after it was read', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const realRead = fs.readSync as (
      fd: number, buffer: NodeJS.ArrayBufferView, offset: number, length: number, position: number | null,
    ) => number
    let mutated = false
    vi.spyOn(fs, 'readSync').mockImplementation(((
      fd: number, buffer: NodeJS.ArrayBufferView, offset: number, length: number, position: number | null,
    ) => {
      const count = realRead(fd, buffer, offset, length, position)
      if (!mutated && Number(fs.fstatSync(fd, { bigint: true }).size) <= MAX_MANIFEST_BYTES) {
        mutated = true
        const manifestPath = path.join(storage, MANIFEST_NAME)
        fs.renameSync(manifestPath, path.join(storage, 'manifest.old'))
        fs.writeFileSync(manifestPath, JSON.stringify(manifestFor(DEFAULT_PDF)))
        fs.chmodSync(manifestPath, 0o600)
      }
      return count
    }) as unknown as typeof fs.readSync)

    expectInvalid(() => read(storage))
    expect(mutated).toBe(true)
  })

  it('rejects a manifest whose observed uid does not match the process', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const uid = process.getuid?.() ?? 0
    vi.spyOn(process, 'getuid').mockReturnValue(uid + 1)

    expectInvalid(() => read(storage))
  })

  it('rejects a FIFO in place of the manifest instead of blocking', () => {
    const storage = makeStorage()
    fs.writeFileSync(path.join(storage, SOURCE_NAME), DEFAULT_PDF)
    fs.chmodSync(path.join(storage, SOURCE_NAME), 0o600)
    const fifo = path.join(storage, MANIFEST_NAME)
    const created = spawnSync('mkfifo', [fifo], { encoding: 'utf8' })
    expect(created.status).toBe(0)
    fs.chmodSync(fifo, 0o600)

    const started = Date.now()
    expectInvalid(() => read(storage))
    expect(Date.now() - started).toBeLessThan(5_000)
  })
})

describe('readImportSource manifest protocol', () => {
  const cases: Array<[string, ManifestOverrides]> = [
    ['protocol other than 1', { protocol: 2 }],
    ['non-integer protocol', { protocol: '1' }],
    ['run_id mismatch', { run_id: 'b'.repeat(32) }],
    ['wrong filename', { filename: 'other.pdf' }],
    ['wrong media type', { media_type: 'text/plain' }],
    ['float size', { size_bytes: 1.5 }],
    ['negative size', { size_bytes: -1 }],
    ['size mismatch', { size_bytes: DEFAULT_PDF.length + 1 }],
    ['uppercase sha256', { sha256: createHash('sha256').update(DEFAULT_PDF).digest('hex').toUpperCase() }],
    ['short sha256', { sha256: 'a'.repeat(63) }],
    ['wrong sha256', { sha256: 'a'.repeat(64) }],
    ['extra key', { extra: true }],
  ]

  it.each(cases)('rejects %s', (_label, overrides) => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    writeFixture(storage, { pdf, manifest: manifestFor(pdf, overrides) })

    expectInvalid(() => read(storage))
  })

  it.each([
    ['protocol', 'protocol'],
    ['run_id', 'run_id'],
    ['filename', 'filename'],
    ['media_type', 'media_type'],
    ['size_bytes', 'size_bytes'],
    ['sha256', 'sha256'],
  ])('rejects a manifest missing %s', (_label, key) => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    const manifest = manifestFor(pdf)
    delete manifest[key]
    writeFixture(storage, { pdf, manifest })

    expectInvalid(() => read(storage))
  })

  it('rejects a non-object manifest', () => {
    const storage = makeStorage()
    writeFixture(storage, { manifestRaw: Buffer.from('[]') })

    expectInvalid(() => read(storage))
  })

  it('rejects a manifest with invalid UTF-8', () => {
    const storage = makeStorage()
    writeFixture(storage, { manifestRaw: Buffer.from([0x7b, 0xff, 0x7d]) })

    expectInvalid(() => read(storage))
  })

  it('rejects an empty manifest before parsing', () => {
    const storage = makeStorage()
    writeFixture(storage, { manifestRaw: Buffer.alloc(0) })

    expectInvalid(() => read(storage))
  })

  it('rejects a manifest larger than 1024 bytes', () => {
    const storage = makeStorage()
    writeFixture(storage, { manifestRaw: Buffer.alloc(MAX_MANIFEST_BYTES + 1, 0x20) })

    expectInvalid(() => read(storage))
  })

  it('rejects an empty PDF', () => {
    const storage = makeStorage()
    const pdf = Buffer.alloc(0)
    writeFixture(storage, { pdf, manifest: manifestFor(pdf) })

    expectInvalid(() => read(storage))
  })

  it.each([
    ['missing header', Buffer.from('xPDF-1.7\n%%EOF')],
    ['header only', Buffer.from('%PDF-')],
    ['missing EOF', Buffer.from('%PDF-1.7\ntrailer')],
    ['non-ASCII trailing byte', Buffer.concat([Buffer.from('%PDF-1.7\n%%EOF'), Buffer.from([0x80])])],
  ])('rejects a PDF with %s', (_label, pdf) => {
    const storage = makeStorage()
    writeFixture(storage, { pdf, manifest: manifestFor(pdf) })

    expectInvalid(() => read(storage))
  })

  it('rejects a PDF larger than 2 MiB', () => {
    const storage = makeStorage()
    const pdf = Buffer.concat([
      Buffer.from('%PDF-'),
      Buffer.alloc(MAX_PDF_BYTES - 9),
      Buffer.from('%%EOF'),
    ])
    writeFixture(storage, { pdf, manifest: manifestFor(pdf) })

    expectInvalid(() => read(storage))
  })
})

describe('readImportSource process isolation', () => {
  it('rejects a FIFO manifest in a child process without hanging', () => {
    const storage = makeStorage()
    const outside = makeDirectory()
    fs.writeFileSync(path.join(storage, SOURCE_NAME), DEFAULT_PDF)
    fs.chmodSync(path.join(storage, SOURCE_NAME), 0o600)
    const fifo = path.join(storage, MANIFEST_NAME)
    expect(spawnSync('mkfifo', [fifo], { encoding: 'utf8' }).status).toBe(0)
    fs.chmodSync(fifo, 0o600)

    const fixture = path.join(process.cwd(), 'tests', 'e2e', 'import-source-fixture.ts')
    expect(fs.existsSync(fixture)).toBe(true)
    const child = path.join(outside, 'probe.mjs')
    fs.writeFileSync(child, [
      `import { readImportSource } from ${JSON.stringify(fixture)}`,
      'try {',
      `  readImportSource({ run_id: ${JSON.stringify(RUN_ID)}, storage: ${JSON.stringify(storage)}, fake_cases: 'import_pipeline' })`,
      "  console.log('ACCEPTED')",
      '} catch (error) {',
      "  console.log('ERROR:' + error.message)",
      '}',
    ].join('\n'))

    const result = spawnSync(process.execPath, [child], { encoding: 'utf8', timeout: 10_000 })
    expect(result.error).toBeUndefined()
    expect(result.status).toBe(0)
    expect(result.stdout.trim()).toBe(`ERROR:${ERROR}`)
  })
})

describe('readImportSource exact takeover case', () => {
  it('accepts the exact import_worker_takeover case', () => {
    const storage = makeStorage()
    const { pdf } = writeFixture(storage)
    const payload = read(storage, { fake_cases: 'import_worker_takeover' })
    expect(payload.buffer.equals(pdf)).toBe(true)
    expect(Object.isFrozen(payload)).toBe(true)
  })

  it('holds and closes all three descriptors for the takeover case', () => {
    const storage = makeStorage()
    writeFixture(storage)
    const { opened, closed } = trackDescriptors()
    read(storage, { fake_cases: 'import_worker_takeover' })
    expect(opened).toHaveLength(3)
    expectAllClosed(opened, closed)
  })

  it.each([
    ['prefix', 'import_worker_takeover_x'],
    ['trailing space', 'import_worker_takeover '],
    ['leading space', ' import_worker_takeover'],
    ['uppercase', 'IMPORT_WORKER_TAKEOVER'],
    ['mixed case', 'Import_worker_takeover'],
    ['comma list', 'import_pipeline,import_worker_takeover'],
    ['reverse comma list', 'import_worker_takeover,import_pipeline'],
    ['space list', 'import_pipeline import_worker_takeover'],
    ['newline', 'import_worker_takeover\n'],
    ['empty', ''],
    ['truncated', 'import_worker'],
    ['path traversal', 'import_worker_takeover/../import_pipeline'],
  ])('rejects a %s fake_cases variant before opening any file', (_label, fakeCases) => {
    const storage = makeStorage()
    writeFixture(storage)
    const { opened } = trackDescriptors()
    expectInvalid(() => read(storage, { fake_cases: fakeCases }))
    expect(opened).toHaveLength(0)
  })

  it('rejects a list-shaped fake_cases value', () => {
    const storage = makeStorage()
    writeFixture(storage)
    expectInvalid(() => read(storage, { fake_cases: ['import_pipeline', 'import_worker_takeover'] }))
  })

  it('still rejects a changed manifest digest for the takeover case', () => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    writeFixture(storage, { pdf, manifest: manifestFor(pdf, { sha256: 'b'.repeat(64) }) })
    expectInvalid(() => read(storage, { fake_cases: 'import_worker_takeover' }))
  })

  it('still rejects a changed PDF size for the takeover case', () => {
    const storage = makeStorage()
    const pdf = DEFAULT_PDF
    writeFixture(storage, { pdf, manifest: manifestFor(pdf, { size_bytes: pdf.length + 1 }) })
    expectInvalid(() => read(storage, { fake_cases: 'import_worker_takeover' }))
  })
})
