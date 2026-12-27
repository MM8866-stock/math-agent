// 模块职责：可复用原卷照片查看器（支持左右旋转 90°、缩放、页角色徽章、键盘左右翻页与 Esc 关闭）。

'use client'

import { ChevronLeft, ChevronRight, RotateCcw, RotateCw, ZoomIn, ZoomOut } from 'lucide-react'
import { useEffect, useState } from 'react'

import { storedPages } from '@/lib/api/learningGrading'

import { gradingErrorMessage } from './GradingTypes'
import styles from './OriginalPhotoViewer.module.css'

const ROLE_LABEL: Record<string, string> = {
  question: '试题页',
  answer: '答题卡页',
  extra: '补充页',
}

export interface OriginalPhotoViewerProps {
  studentId: string
  runId: string
  title: string
  initialPage?: number
  pageRoles?: string[] | null
  onClose: () => void
}

export function OriginalPhotoViewer({
  studentId,
  runId,
  title,
  initialPage = 1,
  pageRoles,
  onClose,
}: OriginalPhotoViewerProps) {
  const [state, setState] = useState<{ pages?: string[]; loading: boolean; error?: string }>({ loading: true })
  const [page, setPage] = useState(Math.max(1, initialPage))
  const [rotation, setRotation] = useState(0)
  const [zoom, setZoom] = useState(1)

  useEffect(() => {
    const controller = new AbortController()
    storedPages(studentId, runId, controller.signal)
      .then((pages) => {
        if (controller.signal.aborted) return
        setState({ pages, loading: false })
        setPage((prev) => Math.min(Math.max(1, prev), Math.max(1, pages.length)))
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setState({ loading: false, error: gradingErrorMessage(error, '原卷照片加载失败，请重试。') })
        }
      })
    return () => controller.abort()
  }, [studentId, runId])

  const total = state.pages?.length ?? 0

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') onClose()
      else if (event.key === 'ArrowLeft' && total > 1) {
        setPage((prev) => Math.max(1, prev - 1))
        setRotation(0)
        setZoom(1)
      } else if (event.key === 'ArrowRight' && total > 1) {
        setPage((prev) => Math.min(total, prev + 1))
        setRotation(0)
        setZoom(1)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose, total])

  function changePage(next: number) {
    setPage(next)
    setRotation(0)
    setZoom(1)
  }

  const currentRole = pageRoles && pageRoles[page - 1] ? ROLE_LABEL[pageRoles[page - 1]] : null
  const currentSrc = state.pages ? state.pages[page - 1] : undefined

  return (
    <div className={styles.overlay} role="dialog" aria-modal="true" aria-label="原卷照片对照">
      <div className={styles.panel}>
        <div className={styles.bar}>
          <div className={styles.titleGroup}>
            <strong>{title} · 第 {page}{total > 0 ? ` / ${total}` : ''} 页</strong>
            {currentRole && <span className={styles.roleBadge}>{currentRole}</span>}
          </div>
          <div className={styles.controls}>
            <button
              type="button"
              className={styles.btn}
              aria-label="向左旋转90度"
              onClick={() => setRotation((prev) => (prev - 90) % 360)}
            >
              <RotateCcw size={13} aria-hidden />左旋
            </button>
            <button
              type="button"
              className={styles.btn}
              aria-label="向右旋转90度"
              onClick={() => setRotation((prev) => (prev + 90) % 360)}
            >
              <RotateCw size={13} aria-hidden />右旋
            </button>
            <button
              type="button"
              className={styles.btn}
              aria-label="缩小"
              disabled={zoom <= 0.5}
              onClick={() => setZoom((prev) => Math.max(0.5, Number((prev - 0.25).toFixed(2))))}
            >
              <ZoomOut size={13} aria-hidden />
            </button>
            <span className={styles.zoomText}>{Math.round(zoom * 100)}%</span>
            <button
              type="button"
              className={styles.btn}
              aria-label="放大"
              disabled={zoom >= 3}
              onClick={() => setZoom((prev) => Math.min(3, Number((prev + 0.25).toFixed(2))))}
            >
              <ZoomIn size={13} aria-hidden />
            </button>
            <button
              type="button"
              className={styles.btn}
              onClick={() => { setRotation(0); setZoom(1) }}
            >
              复原
            </button>
            {total > 1 && (
              <>
                <button
                  type="button"
                  className={styles.btn}
                  disabled={page <= 1}
                  aria-label="上一页"
                  onClick={() => changePage(page - 1)}
                >
                  <ChevronLeft size={13} aria-hidden />上一页
                </button>
                <button
                  type="button"
                  className={styles.btn}
                  disabled={page >= total}
                  aria-label="下一页"
                  onClick={() => changePage(page + 1)}
                >
                  下一页<ChevronRight size={13} aria-hidden />
                </button>
              </>
            )}
            <button type="button" className={styles.btn} onClick={onClose}>关闭</button>
          </div>
        </div>
        <div className={styles.body}>
          {state.loading ? (
            <p role="status" className={styles.notice}>正在加载原卷照片…</p>
          ) : state.error ? (
            <p role="alert" className={styles.error}>{state.error}</p>
          ) : currentSrc ? (
            <div className={styles.imageWrap} style={{ transform: `rotate(${rotation}deg) scale(${zoom})` }}>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={currentSrc} alt={`${title} 第 ${page} 页原卷`} className={styles.image} />
            </div>
          ) : (
            <p className={styles.notice}>未找到对应页原卷照片。</p>
          )}
        </div>
        <p className={styles.hint}>提示：可用键盘左右方向键翻页，Esc 关闭；旋转仅影响当前阅读视图，不修改原图。</p>
      </div>
    </div>
  )
}
