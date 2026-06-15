import { describe, expect, it } from 'vitest'
import {
  MAX_IMPORT_FILE_SIZE,
  buildImportTree,
  formatFileSize,
  getImportFilesFromEvent,
  isSupportedImportFile,
  pathForFile,
  runLimitedConcurrency,
  walkFileSystemEntry,
  type FileSystemEntryLike,
  type ImportEntryBase,
} from '@/lib/import-workspace'

function makeFile(name: string, size = 10, type = 'application/pdf') {
  return new File(['x'.repeat(size)], name, { type })
}

function makeFileEntry(name: string, file = makeFile(name)): FileSystemEntryLike {
  return {
    name,
    isFile: true,
    isDirectory: false,
    file: (success: (file: File) => void) => success(file),
  } as FileSystemEntryLike
}

function makeDirectoryEntry(name: string, children: FileSystemEntryLike[]): FileSystemEntryLike {
  let hasRead = false
  return {
    name,
    isFile: false,
    isDirectory: true,
    createReader: () => ({
      readEntries: (success: (entries: FileSystemEntryLike[]) => void) => {
        if (hasRead) success([])
        else {
          hasRead = true
          success(children)
        }
      },
    }),
  } as FileSystemEntryLike
}

describe('import workspace helpers', () => {
  it('accepts supported import file extensions and rejects unsupported or oversized files', () => {
    expect(isSupportedImportFile(makeFile('paper.PDF'))).toBe(true)
    expect(isSupportedImportFile(makeFile('diagram.webp'))).toBe(true)
    expect(isSupportedImportFile(makeFile('worksheet.docx'))).toBe(true)
    expect(isSupportedImportFile(makeFile('notes.txt', 10, 'text/plain'))).toBe(false)
    expect(isSupportedImportFile(makeFile('huge.pdf', MAX_IMPORT_FILE_SIZE + 1))).toBe(false)
  })

  it('prefers webkitRelativePath so folder imports keep their original hierarchy', () => {
    const file = makeFile('chapter-1.pdf')
    Object.defineProperty(file, 'webkitRelativePath', {
      value: 'grade10/algebra/chapter-1.pdf',
      configurable: true,
    })

    expect(pathForFile(file)).toBe('grade10/algebra/chapter-1.pdf')
  })

  it('walks nested folder entries recursively and writes relative paths onto files', async () => {
    const root = makeDirectoryEntry('root', [
      makeFileEntry('top.pdf'),
      makeDirectoryEntry('nested', [makeFileEntry('deep.docx')]),
    ])

    const files = await walkFileSystemEntry(root)

    expect(files).toHaveLength(2)
    expect(files.map((file) => file.webkitRelativePath).sort()).toEqual([
      'root/nested/deep.docx',
      'root/top.pdf',
    ])
  })


  it('reads files from file input-like events without depending on Event instanceof checks', async () => {
    const files = await getImportFilesFromEvent({
      target: {
        files: [makeFile('input.pdf'), makeFile('input.docx'), makeFile('ignore.txt', 10, 'text/plain')],
      },
    })

    expect(files.map((file) => file.name)).toEqual(['input.pdf', 'input.docx'])
  })

  it('builds a foldable tree from imported file paths without duplicating shared folders', () => {
    const entries: ImportEntryBase[] = [
      { id: '1', file: makeFile('a.pdf'), path: 'root/a.pdf', uploadState: 'idle' },
      { id: '2', file: makeFile('b.pdf'), path: 'root/nested/b.pdf', uploadState: 'done' },
      { id: '3', file: makeFile('c.pdf'), path: 'root/nested/deeper/c.pdf', uploadState: 'approved' },
    ]

    const tree = buildImportTree(entries)
    const root = tree.children[0]
    const nested = root.children.find((child) => child.name === 'nested')
    const deeper = nested?.children.find((child) => child.name === 'deeper')

    expect(root.name).toBe('root')
    expect(root.type).toBe('folder')
    expect(root.children).toHaveLength(2)
    expect(nested?.type).toBe('folder')
    expect(deeper?.children[0].entry?.id).toBe('3')
  })

  it('formats byte sizes for the upload statistics cards', () => {
    expect(formatFileSize(512)).toBe('0.5 KB')
    expect(formatFileSize(2 * 1024 * 1024)).toBe('2.00 MB')
  })

  it('runs upload work with a concurrency limit', async () => {
    let activeCount = 0
    let maxActiveCount = 0
    const completed: number[] = []

    await runLimitedConcurrency([1, 2, 3, 4, 5], 2, async (item) => {
      activeCount += 1
      maxActiveCount = Math.max(maxActiveCount, activeCount)
      await new Promise((resolve) => setTimeout(resolve, 5))
      completed.push(item)
      activeCount -= 1
    })

    expect(maxActiveCount).toBeLessThanOrEqual(2)
    expect(completed.sort()).toEqual([1, 2, 3, 4, 5])
  })
})
