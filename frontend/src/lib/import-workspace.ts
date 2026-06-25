export type UploadState = 'idle' | 'uploading' | 'polling' | 'done' | 'approved' | 'error'

export type ImportEntryBase = {
  id: string
  file?: File
  path: string
  uploadState: UploadState
}

export type ImportTreeNode<TEntry extends ImportEntryBase = ImportEntryBase> = {
  name: string
  path: string
  type: 'folder' | 'file'
  children: ImportTreeNode<TEntry>[]
  entry?: TEntry
}

export type FileSystemEntryLike = {
  name: string
  isFile: boolean
  isDirectory: boolean
}

type FileSystemFileEntryLike = FileSystemEntryLike & {
  file: (successCallback: (file: File) => void, errorCallback?: (error: DOMException) => void) => void
}

type FileSystemDirectoryReaderLike = {
  readEntries: (successCallback: (entries: FileSystemEntryLike[]) => void, errorCallback?: (error: DOMException) => void) => void
}

type FileSystemDirectoryEntryLike = FileSystemEntryLike & {
  createReader: () => FileSystemDirectoryReaderLike
}

type DataTransferItemWithEntry = DataTransferItem & {
  webkitGetAsEntry?: () => FileSystemEntryLike | null
}

export const ACCEPTED_EXTENSIONS = ['.pdf', '.docx', '.png', '.jpg', '.jpeg', '.webp']
// 前端白名单和后端上传校验保持一致，先在浏览器侧过滤掉不会进入解析链路的文件。
export const ACCEPTED_DROPZONE_TYPES = {
  'application/pdf': ['.pdf'],
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': ['.docx'],
  'image/png': ['.png'],
  'image/jpeg': ['.jpg', '.jpeg'],
  'image/webp': ['.webp'],
}
export const MAX_IMPORT_FILE_SIZE = 100 * 1024 * 1024

export function pathForFile(file: File) {
  // webkitRelativePath 保留用户拖入文件夹时的相对目录，用来构建批量导入树。
  return file.webkitRelativePath || file.name
}

export function isSupportedImportFile(file: File) {
  // 文件类型和大小在前端先拦一层，避免批量导入时把无效文件排入上传队列。
  const lower = file.name.toLowerCase()
  return ACCEPTED_EXTENSIONS.some((ext) => lower.endsWith(ext)) && file.size <= MAX_IMPORT_FILE_SIZE
}

export function formatFileSize(size: number) {
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(2)} MB`
}

export async function runLimitedConcurrency<T>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<void>,
) {
  // 批量上传/轮询限制并发，既保护后端任务队列，也避免浏览器同时打开太多请求。
  if (items.length === 0 || limit <= 0) return

  let nextIndex = 0
  const workerCount = Math.min(limit, items.length)
  await Promise.all(
    Array.from({ length: workerCount }, async () => {
      while (nextIndex < items.length) {
        const item = items[nextIndex]
        nextIndex += 1
        await worker(item)
      }
    }),
  )
}

function readDirectoryEntries(reader: FileSystemDirectoryReaderLike): Promise<FileSystemEntryLike[]> {
  return new Promise((resolve, reject) => {
    const entries: FileSystemEntryLike[] = []
    const readBatch = () => {
      // Chrome 的目录 reader 需要反复 readEntries，直到返回空数组才算读取完整。
      reader.readEntries((batch) => {
        if (batch.length === 0) resolve(entries)
        else {
          entries.push(...batch)
          readBatch()
        }
      }, reject)
    }
    readBatch()
  })
}

export async function walkFileSystemEntry(entry: FileSystemEntryLike, parentPath = ''): Promise<File[]> {
  const fullPath = parentPath ? `${parentPath}/${entry.name}` : entry.name
  if (entry.isFile) {
    // 给 File 补回相对路径，后续批量导入树和批次展示都依赖这个路径。
    const fileEntry = entry as FileSystemFileEntryLike
    const file = await new Promise<File>((resolve, reject) => fileEntry.file(resolve, reject))
    Object.defineProperty(file, 'webkitRelativePath', { value: fullPath, configurable: true })
    return [file]
  }
  if (entry.isDirectory) {
    // 文件夹拖拽会递归展开成文件列表，再统一按导入白名单过滤。
    const reader = (entry as FileSystemDirectoryEntryLike).createReader()
    const entries = await readDirectoryEntries(reader)
    const nested = await Promise.all(entries.map((item) => walkFileSystemEntry(item, fullPath)))
    return nested.flat()
  }
  return []
}

type FileInputEventLike = {
  target?: {
    files?: FileList | File[] | null
  }
}

function getTargetFiles(event: unknown) {
  return (event as FileInputEventLike).target?.files
}

export async function getImportFilesFromEvent(event: unknown): Promise<File[]> {
  const targetFiles = getTargetFiles(event)
  if (targetFiles) {
    // 普通 input 上传直接读取 FileList；目录上传时浏览器会带 webkitRelativePath。
    return Array.from(targetFiles).filter(isSupportedImportFile)
  }

  if (event instanceof DragEvent && event.dataTransfer?.items) {
    // 拖拽文件夹优先走 webkitGetAsEntry，才能保留目录结构和递归子文件。
    const items = Array.from(event.dataTransfer.items) as DataTransferItemWithEntry[]
    const entries = items.map((item) => item.webkitGetAsEntry?.()).filter(Boolean) as FileSystemEntryLike[]
    if (entries.length > 0) {
      const walked = await Promise.all(entries.map((entry) => walkFileSystemEntry(entry)))
      return walked.flat().filter(isSupportedImportFile)
    }
  }
  if (event instanceof DragEvent) {
    // 不支持目录 entry 的浏览器退回普通文件拖拽模式。
    return Array.from(event.dataTransfer?.files || []).filter(isSupportedImportFile)
  }
  return []
}

export function buildImportTree<TEntry extends ImportEntryBase>(entries: TEntry[]): ImportTreeNode<TEntry> {
  // 导入树只是前端展示结构，叶子节点保留 entry，文件夹节点负责聚合路径层级。
  const root: ImportTreeNode<TEntry> = { name: '全部文件', path: '', type: 'folder', children: [] }
  entries.forEach((entry) => {
    const parts = entry.path.split('/').filter(Boolean)
    let cursor = root
    parts.forEach((part, index) => {
      const isFile = index === parts.length - 1
      const nextPath = parts.slice(0, index + 1).join('/')
      let node = cursor.children.find((child) => child.name === part && child.type === (isFile ? 'file' : 'folder'))
      if (!node) {
        node = {
          name: part,
          path: nextPath,
          type: isFile ? 'file' : 'folder',
          children: [],
          entry: isFile ? entry : undefined,
        }
        cursor.children.push(node)
      }
      cursor = node
    })
  })
  return root
}
