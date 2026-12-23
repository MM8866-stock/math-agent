// 模块职责：学情批改「查看原卷」按需预览上下文、紧凑触发按钮与原生模态弹窗（仅内存复用，不持久缓存）。

'use client'

import { isAxiosError } from 'axios'
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  Eye,
  FileText,
  Info,
  Loader2,
  RefreshCw,
  UploadCloud,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react'

import { previewGrading, storedPages, type GradingRun } from '@/lib/api/learningGrading'

import {
  GRADING_ACCEPT,
  GRADING_MAX_PDF_PAGES,
  formatFileSize,
  gradingErrorMessage,
  validateGradingFile,
  gradingTitle,
} from './GradingTypes'
import styles from './SheetPreview.module.css'

const ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3] as const
const DEFAULT_ZOOM_INDEX = 2 // 100%
const SAFE_JPEG_PREFIX = 'data:image/jpeg;base64,'
const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export interface SheetPreviewProviderProps {
  studentId: string
  run: GradingRun
  file: File | null
  children: ReactNode
}

export interface SheetPageButtonProps {
  page: number | null
}

interface SheetPreviewContextValue {
  pageCount: number
  openPreview: (page: number | null) => void
}

const SheetPreviewContext = createContext<SheetPreviewContextValue | null>(null)

function clampPage(page: number | null, totalPages: number): number {
  const safeTotal = Number.isFinite(totalPages) ? Math.max(1, Math.trunc(totalPages)) : 1
  if (page === null || !Number.isFinite(page)) return 1
  return Math.min(Math.max(1, Math.trunc(page)), safeTotal)
}

function isCanceledRequest(error: unknown, signal: AbortSignal): boolean {
  if (signal.aborted) return true
  if (isAxiosError(error) && error.code === 'ERR_CANCELED') return true
  return error instanceof Error && (error.name === 'AbortError' || error.name === 'CanceledError')
}

function parseSafePreviewPages(raw: unknown): string[] | null {
  if (!Array.isArray(raw) || raw.length === 0) return null
  const valid: string[] = []
  for (const item of raw) {
    if (
      typeof item !== 'string'
      || !item.startsWith(SAFE_JPEG_PREFIX)
      || item.length <= SAFE_JPEG_PREFIX.length
      || /[\s"'<>]/.test(item)
    ) {
      return null
    }
    valid.push(item)
  }
  return valid
}

export function SheetPreviewProvider({
  studentId,
  run,
  file,
  children,
}: SheetPreviewProviderProps) {
  const [open, setOpen] = useState(false)
  const [currentPage, setCurrentPage] = useState(1)
  const [zoomIndex, setZoomIndex] = useState(DEFAULT_ZOOM_INDEX)
  const [pages, setPages] = useState<string[] | null>(null)
  const [localFile, setLocalFile] = useState<File | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)

  const mountedRef = useRef(true)
  const controllerRef = useRef<AbortController | null>(null)
  const targetRef = useRef({ studentId, runId: run.id })

  useEffect(() => {
    targetRef.current = { studentId, runId: run.id }
  }, [run.id, studentId])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      controllerRef.current?.abort()
      controllerRef.current = null
    }
  }, [])

  const effectiveFile = localFile ?? file
  // 学生端上传的照片留存在服务端，直接读取，不需要老师重新选择原件。
  const stored = run.work_kind !== null
  const totalPages = pages ? pages.length : Math.max(1, run.page_count)
  const safePage = clampPage(currentPage, totalPages)

  const cancelInFlight = useCallback(() => {
    controllerRef.current?.abort()
    controllerRef.current = null
  }, [])

  const fetchPreview = useCallback(
    async (candidate: File | null) => {
      cancelInFlight()
      const controller = new AbortController()
      controllerRef.current = controller
      const reqStudentId = studentId
      const reqRunId = run.id

      setLoading(true)
      setLoadError(null)
      setFileError(null)

      try {
        const result = candidate
          ? await previewGrading(reqStudentId, reqRunId, candidate, controller.signal)
          : await storedPages(reqStudentId, reqRunId, controller.signal)
        if (
          controller.signal.aborted
          || !mountedRef.current
          || controllerRef.current !== controller
          || targetRef.current.studentId !== reqStudentId
          || targetRef.current.runId !== reqRunId
        ) {
          return
        }
        const safePages = parseSafePreviewPages(result)
        if (!safePages) {
          setLoadError('原卷预览数据异常，请重新选择原件后重试。')
          return
        }
        setPages(safePages)
        setCurrentPage((prev) => clampPage(prev, safePages.length))
      } catch (error) {
        if (
          isCanceledRequest(error, controller.signal)
          || !mountedRef.current
          || controllerRef.current !== controller
          || targetRef.current.studentId !== reqStudentId
          || targetRef.current.runId !== reqRunId
        ) {
          return
        }
        setLoadError(
          gradingErrorMessage(
            error,
            '加载原卷预览失败，请确认所选文件与本次批改原件完全一致后重试。',
          ),
        )
      } finally {
        if (mountedRef.current && controllerRef.current === controller) {
          controllerRef.current = null
          setLoading(false)
        }
      }
    },
    [cancelInFlight, run.id, studentId],
  )

  const openPreview = useCallback(
    (page: number | null) => {
      if (!(run.page_count > 0)) return
      const targetTotal = pages ? pages.length : run.page_count
      setCurrentPage(clampPage(page, targetTotal))
      setZoomIndex(DEFAULT_ZOOM_INDEX)
      setFileError(null)
      setOpen(true)

      if (!pages && !loading && !loadError && (stored || effectiveFile)) {
        void fetchPreview(stored ? null : effectiveFile)
      }
    },
    [effectiveFile, fetchPreview, loadError, loading, pages, run.page_count, stored],
  )

  const closePreview = useCallback(() => {
    cancelInFlight()
    setLoading(false)
    setOpen(false)
  }, [cancelInFlight])

  const handleSelectFile = useCallback(
    (candidate: File) => {
      const validationError = validateGradingFile(candidate)
      if (validationError) {
        setFileError(validationError)
        return
      }
      setLocalFile(candidate)
      setFileError(null)
      void fetchPreview(candidate)
    },
    [fetchPreview],
  )

  const handleRetry = useCallback(() => {
    if ((!stored && !effectiveFile) || loading) return
    void fetchPreview(stored ? null : effectiveFile)
  }, [effectiveFile, fetchPreview, loading, stored])

  const handleImageDecodeError = useCallback(() => {
    setPages(null)
    setLoadError('预览页渲染失败，请重新选择原件后重试。')
  }, [])

  const contextValue = useMemo<SheetPreviewContextValue>(
    () => ({
      pageCount: run.page_count,
      openPreview,
    }),
    [openPreview, run.page_count],
  )

  const runTitle = gradingTitle(run, '本次答卷')

  return (
    <SheetPreviewContext.Provider value={contextValue}>
      {children}
      {open && (
        <SheetPreviewDialog
          runTitle={runTitle}
          totalPages={totalPages}
          currentPage={safePage}
          zoomIndex={zoomIndex}
          pages={pages}
          activeFile={effectiveFile}
          stored={stored}
          loading={loading}
          loadError={loadError}
          fileError={fileError}
          onClose={closePreview}
          onPageChange={setCurrentPage}
          onZoomIndexChange={setZoomIndex}
          onSelectFile={handleSelectFile}
          onFileError={setFileError}
          onRetry={handleRetry}
          onImageDecodeError={handleImageDecodeError}
        />
      )}
    </SheetPreviewContext.Provider>
  )
}

export function SheetPageButton({ page }: SheetPageButtonProps) {
  const ctx = useContext(SheetPreviewContext)
  if (!ctx || !(ctx.pageCount > 0)) return null

  const targetPage = clampPage(page, ctx.pageCount)

  return (
    <button
      type="button"
      className={styles.triggerBtn}
      title={`查看原卷第 ${targetPage} 页`}
      onClick={() => ctx.openPreview(page)}
    >
      <Eye size={12} aria-hidden="true" />
      查看原卷
    </button>
  )
}

interface SheetPreviewDialogProps {
  runTitle: string
  totalPages: number
  currentPage: number
  zoomIndex: number
  pages: string[] | null
  activeFile: File | null
  stored: boolean
  loading: boolean
  loadError: string | null
  fileError: string | null
  onClose: () => void
  onPageChange: (page: number) => void
  onZoomIndexChange: (nextIndex: number) => void
  onSelectFile: (file: File) => void
  onFileError: (message: string | null) => void
  onRetry: () => void
  onImageDecodeError: () => void
}

function SheetPreviewDialog({
  runTitle,
  totalPages,
  currentPage,
  zoomIndex,
  pages,
  activeFile,
  stored,
  loading,
  loadError,
  fileError,
  onClose,
  onPageChange,
  onZoomIndexChange,
  onSelectFile,
  onFileError,
  onRetry,
  onImageDecodeError,
}: SheetPreviewDialogProps) {
  const titleId = useId()
  const fileInputId = useId()
  const dialogRef = useRef<HTMLDialogElement>(null)
  const closeBtnRef = useRef<HTMLButtonElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const viewportRef = useRef<HTMLDivElement>(null)
  const backdropDownRef = useRef(false)

  const [dragActive, setDragActive] = useState(false)

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const element = dialogRef.current
    if (element) {
      if (typeof element.showModal === 'function') {
        if (!element.open) element.showModal()
      } else {
        element.setAttribute('open', '')
      }
    }
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    closeBtnRef.current?.focus()

    return () => {
      if (element) {
        if (typeof element.close === 'function') {
          if (element.open) element.close()
        } else {
          element.removeAttribute('open')
        }
      }
      document.body.style.overflow = previousOverflow
      if (previous && previous.isConnected) {
        previous.focus()
      }
    }
  }, [])

  useEffect(() => {
    const viewport = viewportRef.current
    if (viewport && typeof viewport.scrollTo === 'function') {
      viewport.scrollTo({ top: 0, left: 0 })
    }
  }, [currentPage])

  const hasPages = pages !== null && pages.length > 0

  // 视图在重选原件、加载中与预览图之间切换时，避免因原按钮卸载导致焦点掉回页面底层。
  useEffect(() => {
    const dialog = dialogRef.current
    if (dialog && !dialog.contains(document.activeElement)) {
      closeBtnRef.current?.focus()
    }
  }, [hasPages, loading])
  const currentSrc = hasPages ? (pages[currentPage - 1] ?? null) : null
  const zoom = ZOOM_STEPS[zoomIndex] ?? 1
  const zoomPercent = Math.round(zoom * 100)

  const canPrev = hasPages && currentPage > 1
  const canNext = hasPages && currentPage < totalPages
  const canZoomOut = hasPages && zoomIndex > 0
  const canZoomIn = hasPages && zoomIndex < ZOOM_STEPS.length - 1

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0] ?? null
    // 清空 input 值，允许用户再次选择同名文件。
    event.target.value = ''
    if (!picked) return
    onSelectFile(picked)
  }

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    if (!loading && !dragActive) setDragActive(true)
  }

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setDragActive(false)
    }
  }

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragActive(false)
    if (loading) return
    const dropped = event.dataTransfer.files
    if (!dropped || dropped.length === 0) return
    if (dropped.length > 1) {
      onFileError('一次仅支持选择单个答卷原件，请重新选择单个 PDF 或 PNG / JPEG 文件。')
      return
    }
    const candidate = dropped[0]
    if (candidate) onSelectFile(candidate)
  }

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDialogElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      onClose()
      return
    }

    if (event.key === 'Tab' && dialogRef.current) {
      const focusables = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((node) => node.offsetParent !== null || node.getClientRects().length > 0)
      if (focusables.length > 0) {
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault()
          last.focus()
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault()
          first.focus()
        }
      }
      return
    }

    if (!hasPages) return
    const target = event.target
    if (
      target instanceof HTMLInputElement
      || target instanceof HTMLTextAreaElement
      || target instanceof HTMLSelectElement
    ) {
      return
    }

    if (event.key === 'ArrowLeft' && canPrev) {
      event.preventDefault()
      onPageChange(currentPage - 1)
    } else if (event.key === 'ArrowRight' && canNext) {
      event.preventDefault()
      onPageChange(currentPage + 1)
    } else if ((event.key === '+' || event.key === '=') && canZoomIn) {
      event.preventDefault()
      onZoomIndexChange(zoomIndex + 1)
    } else if (event.key === '-' && canZoomOut) {
      event.preventDefault()
      onZoomIndexChange(zoomIndex - 1)
    } else if (event.key === '0' && zoomIndex !== DEFAULT_ZOOM_INDEX) {
      event.preventDefault()
      onZoomIndexChange(DEFAULT_ZOOM_INDEX)
    }
  }

  const activeError = fileError ?? loadError

  return (
    <dialog
      ref={dialogRef}
      className={`${styles.dialog} ${hasPages ? styles.dialogWithPages : ''}`}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onKeyDown={handleKeyDown}
      onMouseDown={(event) => {
        backdropDownRef.current = event.target === event.currentTarget
      }}
      onClick={(event) => {
        if (backdropDownRef.current && event.target === event.currentTarget) {
          onClose()
        }
        backdropDownRef.current = false
      }}
    >
      <header className={styles.dialogHeader}>
        <div className={styles.headerHeading}>
          <div className={styles.titleRow}>
            <h2 id={titleId} className={styles.dialogTitle}>
              查看原卷
            </h2>
            <span className={styles.pageBadge}>
              第 {currentPage} / {totalPages} 页
            </span>
          </div>
          <p className={styles.dialogSubtitle}>{runTitle}</p>
        </div>

        <button
          ref={closeBtnRef}
          type="button"
          className={styles.ghostBtn}
          aria-label="关闭原卷预览"
          onClick={onClose}
        >
          <X size={16} aria-hidden="true" />
          关闭
        </button>
      </header>

      {hasPages && currentSrc ? (
        <>
          <div className={styles.toolbar} role="toolbar" aria-label="原卷翻页与缩放控制">
            <div className={styles.toolbarGroup}>
              <button
                type="button"
                className={styles.toolBtn}
                disabled={!canPrev}
                onClick={() => onPageChange(currentPage - 1)}
              >
                <ChevronLeft size={15} aria-hidden="true" />
                上一页
              </button>
              <span className={styles.pageCounter} aria-live="polite">
                第 {currentPage} / {totalPages} 页
              </span>
              <button
                type="button"
                className={styles.toolBtn}
                disabled={!canNext}
                onClick={() => onPageChange(currentPage + 1)}
              >
                下一页
                <ChevronRight size={15} aria-hidden="true" />
              </button>
            </div>

            <div className={styles.toolbarGroup}>
              <button
                type="button"
                className={styles.toolBtn}
                disabled={!canZoomOut}
                aria-label="缩小原卷"
                onClick={() => onZoomIndexChange(zoomIndex - 1)}
              >
                <ZoomOut size={15} aria-hidden="true" />
                缩小
              </button>
              <button
                type="button"
                className={`${styles.toolBtn} ${styles.zoomResetBtn}`}
                disabled={zoomIndex === DEFAULT_ZOOM_INDEX}
                aria-label="重置缩放为 100%"
                title="重置缩放为 100%"
                onClick={() => onZoomIndexChange(DEFAULT_ZOOM_INDEX)}
              >
                {zoomPercent}%
              </button>
              <button
                type="button"
                className={styles.toolBtn}
                disabled={!canZoomIn}
                aria-label="放大原卷"
                onClick={() => onZoomIndexChange(zoomIndex + 1)}
              >
                <ZoomIn size={15} aria-hidden="true" />
                放大
              </button>
            </div>
          </div>

          <div ref={viewportRef} className={styles.viewport}>
            {/* eslint-disable-next-line @next/next/no-img-element -- 预览图来自服务端临时渲染的 data:image/jpeg;base64 数据地址，无法经 Next 图片优化器处理。 */}
            <img
              src={currentSrc}
              alt={`答卷原件第 ${currentPage} 页（共 ${totalPages} 页）`}
              className={styles.pageImage}
              style={{ width: `${zoomPercent}%` }}
              draggable={false}
              onError={onImageDecodeError}
            />
          </div>

          <footer className={styles.dialogFooter}>
            <span>
              {stored
                ? '照片来自学生端上传，已在本机留存。'
                : '预览图仅保存在当前页面内存中，离开本次批改后自动清除，系统不保留原件。'}
            </span>
            <span className={styles.shortcutHint}>方向键翻页 · +/- 缩放 · ESC 关闭</span>
          </footer>
        </>
      ) : loading ? (
        <div className={styles.panelBody}>
          <div className={styles.statePanel} role="status" aria-live="polite">
            <span className={styles.stateIcon} aria-hidden="true">
              <Loader2 size={22} className={styles.spin} />
            </span>
            <p className={styles.stateTitle}>{stored ? '正在读取学生上传的照片…' : '正在核对原件并临时渲染预览…'}</p>
            <p className={styles.stateDesc}>
              {stored
                ? '只读取留存的照片，不重新批改，也不产生模型计费。关闭窗口可随时取消加载。'
                : '服务端仅校验所选文件与本次批改原件是否一致并临时生成页面预览图，不保存原件、不重新批改，也不产生模型计费。关闭窗口可随时取消加载。'}
            </p>
            {activeFile && (
              <span className={styles.filePill}>
                <FileText size={13} aria-hidden="true" />
                <span className={styles.filePillName}>{activeFile.name}</span>
                <span>{formatFileSize(activeFile.size)}</span>
              </span>
            )}
          </div>
        </div>
      ) : stored ? (
        <div className={styles.panelBody}>
          <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
            <AlertCircle size={17} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <p className={styles.calloutTitle}>无法读取学生上传的照片</p>
              <span>{loadError ?? '照片尚未加载。'}</span>
            </div>
          </div>
          <div className={styles.dropzoneActions}>
            <button type="button" className={styles.secondaryBtn} onClick={onRetry}>
              <RefreshCw size={14} aria-hidden="true" />
              重试加载
            </button>
          </div>
        </div>
      ) : (
        <div className={styles.panelBody}>
          <input
            ref={fileInputRef}
            id={fileInputId}
            type="file"
            accept={GRADING_ACCEPT}
            onChange={handleFileChange}
            className={styles.hiddenFileInput}
          />

          <div className={`${styles.callout} ${styles.calloutBlue}`} role="note">
            <Info size={17} className={styles.calloutIcon} aria-hidden="true" />
            <div className={styles.calloutBody}>
              <p className={styles.calloutTitle}>仅核对并临时预览，不重新批改、不计费</p>
              <span>
                系统不保存原件。请重新选择<strong>提交时的同一份答卷</strong>，系统核验后临时生成预览图。
              </span>
            </div>
          </div>

          {activeError && (
            <div className={`${styles.callout} ${styles.calloutRed}`} role="alert">
              <AlertCircle size={17} className={styles.calloutIcon} aria-hidden="true" />
              <div className={styles.calloutBody}>
                <p className={styles.calloutTitle}>
                  {fileError ? '所选文件不符合要求' : '无法加载原卷预览'}
                </p>
                <span>{activeError}</span>
              </div>
            </div>
          )}

          <div
            className={`${styles.dropzone} ${dragActive ? styles.dropzoneActive : ''}`}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
          >
            <span className={styles.dropzoneIcon} aria-hidden="true">
              <UploadCloud size={20} />
            </span>
            <p className={styles.dropzoneTitle}>
              {activeFile ? '请重新选择与本次批改完全相同的原件' : '选择本次批改对应的原答卷文件'}
            </p>
            <p className={styles.dropzoneHint}>
              支持拖拽或点击选择单个 PDF（至多 {GRADING_MAX_PDF_PAGES} 页）或 PNG / JPEG 图片，大小不超过 15 MiB。
            </p>
            {activeFile && (
              <span className={styles.filePill}>
                <FileText size={13} aria-hidden="true" />
                <span className={styles.filePillName}>{activeFile.name}</span>
                <span>{formatFileSize(activeFile.size)}</span>
              </span>
            )}
            <div className={styles.dropzoneActions}>
              <button
                type="button"
                className={styles.secondaryBtn}
                onClick={() => fileInputRef.current?.click()}
              >
                <UploadCloud size={15} aria-hidden="true" />
                {activeFile ? '重新选择原件' : '选择原件并预览'}
              </button>
              {activeFile && loadError && !fileError && (
                <button
                  type="button"
                  className={styles.ghostBtn}
                  onClick={onRetry}
                >
                  <RefreshCw size={14} aria-hidden="true" />
                  重试加载
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </dialog>
  )
}
