// Reads fixed input from the already-handshaken owned context. File integrity is
// not a capability: this helper neither issues nor verifies owner authority.
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { TextDecoder } from 'node:util'

const SOURCE_NAME = 'import-source.pdf'
const MANIFEST_NAME = 'import-source.json'
const MAX_PDF_BYTES = 2 * 1024 * 1024
const MAX_MANIFEST_BYTES = 1024
const MANIFEST_KEYS = ['protocol', 'run_id', 'filename', 'media_type', 'size_bytes', 'sha256'].sort()
const ERROR = 'E2E_IMPORT_SOURCE: invalid or changed owned source context'
// Exact owned cases that may read the fixed source. Membership is literal: no
// prefix, case-insensitive, or list-shaped variant is accepted.
const OWNED_CASES: readonly string[] = ['import_pipeline', 'import_worker_takeover']

export interface ImportSourcePayload {
  readonly name: 'import-source.pdf'
  readonly mimeType: 'application/pdf'
  readonly buffer: Buffer
}

function invalid(): never {
  // Do not expose rejected paths, file contents, or underlying filesystem errors.
  throw new Error(ERROR)
}

function pdfEnvelope(buffer: Buffer): boolean {
  if (!buffer.subarray(0, 5).equals(Buffer.from('%PDF-'))) return false
  let end = buffer.length
  // Match Python bytes.rstrip(): ASCII whitespace only, not arbitrary PDF bytes.
  while (end && (buffer[end - 1] === 0x20 || (buffer[end - 1] >= 0x09 && buffer[end - 1] <= 0x0d))) end--
  return end >= 5 && buffer.subarray(end - 5, end).equals(Buffer.from('%%EOF'))
}

export function readImportSource(context: {
  run_id: string; storage: string; fake_cases: string
}): ImportSourcePayload {
  const descriptors: number[] = []
  try {
    if (typeof process.getuid !== 'function' || !OWNED_CASES.includes(context.fake_cases)
      || typeof context.run_id !== 'string' || !/^[0-9a-f]{32}$/.test(context.run_id)
      || typeof context.storage !== 'string' || !path.isAbsolute(context.storage)
      || fs.realpathSync(context.storage) !== context.storage) return invalid()
    const uid = BigInt(process.getuid())
    const storage = context.storage
    const runId = context.run_id
    const directory = fs.openSync(storage,
      fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW)
    descriptors.push(directory)
    const originalDirectory = fs.fstatSync(directory, { bigint: true })

    function checkDirectory(): void {
      if (fs.realpathSync(storage) !== storage) return invalid()
      const held = fs.fstatSync(directory, { bigint: true })
      const named = fs.lstatSync(storage, { bigint: true })
      for (const info of [held, named]) {
        if (!info.isDirectory() || info.uid !== uid || (info.mode & BigInt(0o7777)) !== BigInt(0o700)
          || info.dev !== originalDirectory.dev || info.ino !== originalDirectory.ino) return invalid()
      }
    }

    function checkFile(fd: number, name: string, before: fs.BigIntStats, max: number): void {
      checkDirectory()
      const held = fs.fstatSync(fd, { bigint: true })
      const named = fs.lstatSync(path.join(storage, name), { bigint: true })
      for (const info of [held, named]) {
        if (!info.isFile() || info.uid !== uid || info.nlink !== BigInt(1)
          || (info.mode & BigInt(0o7777)) !== BigInt(0o600)
          || info.size < BigInt(1) || info.size > BigInt(max) || info.dev !== before.dev || info.ino !== before.ino
          || info.size !== before.size || info.mtimeNs !== before.mtimeNs || info.ctimeNs !== before.ctimeNs) return invalid()
      }
    }

    function openFile(name: string, max: number): { fd: number; before: fs.BigIntStats } {
      checkDirectory()
      // Nonblocking open lets a malformed FIFO be rejected by fstat instead of
      // hanging before the regular-file check. It does not change regular reads.
      const fd = fs.openSync(path.join(storage, name),
        fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK)
      descriptors.push(fd)
      const before = fs.fstatSync(fd, { bigint: true })
      checkFile(fd, name, before, max)
      return { fd, before }
    }

    function readFile(file: { fd: number; before: fs.BigIntStats }, name: string, max: number): Buffer {
      checkFile(file.fd, name, file.before, max)
      const bytes = Buffer.alloc(Number(file.before.size) + 1)
      let length = 0
      while (length < bytes.length) {
        const count = fs.readSync(file.fd, bytes, length, bytes.length - length, length)
        if (!Number.isInteger(count) || count < 0 || count > bytes.length - length) return invalid()
        if (count === 0) break
        length += count
      }
      checkFile(file.fd, name, file.before, max)
      if (length !== Number(file.before.size) || length > max) return invalid()
      return bytes.subarray(0, length)
    }

    checkDirectory()
    const manifestFile = openFile(MANIFEST_NAME, MAX_MANIFEST_BYTES)
    const pdfFile = openFile(SOURCE_NAME, MAX_PDF_BYTES)
    // Both FDs stay held until parsing, byte/hash checks, and final identity checks.
    const manifestBytes = readFile(manifestFile, MANIFEST_NAME, MAX_MANIFEST_BYTES)
    const pdf = readFile(pdfFile, SOURCE_NAME, MAX_PDF_BYTES)
    const value: unknown = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(manifestBytes))
    if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).sort().join(',') !== MANIFEST_KEYS.join(',')) return invalid()
    const manifest = value as Record<string, unknown>
    if (manifest.protocol !== 1 || manifest.run_id !== runId || manifest.filename !== SOURCE_NAME
      || manifest.media_type !== 'application/pdf' || typeof manifest.size_bytes !== 'number'
      || !Number.isInteger(manifest.size_bytes) || manifest.size_bytes !== pdf.length
      || typeof manifest.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(manifest.sha256)
      || manifest.sha256 !== createHash('sha256').update(pdf).digest('hex') || !pdfEnvelope(pdf)) return invalid()
    checkFile(manifestFile.fd, MANIFEST_NAME, manifestFile.before, MAX_MANIFEST_BYTES)
    checkFile(pdfFile.fd, SOURCE_NAME, pdfFile.before, MAX_PDF_BYTES)
    checkDirectory()
    const result: ImportSourcePayload = { name: SOURCE_NAME, mimeType: 'application/pdf', buffer: pdf }
    // setInputFiles receives memory bytes, never a path that Playwright reopens.
    // Avoid casually dumping the PDF in object-based test diagnostics.
    Object.defineProperty(result, 'buffer', { enumerable: false })
    return Object.freeze(result)
  } catch {
    return invalid()
  } finally {
    let closeFailed = false
    for (const fd of descriptors.reverse()) {
      try { fs.closeSync(fd) } catch { closeFailed = true }
    }
    if (closeFailed) invalid()
  }
}
