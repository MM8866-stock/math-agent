// 模块职责：通用多选悬浮吸底操作栏（frontend/src/components/FloatingBatchBar.tsx）。

'use client'

import React, { useEffect } from 'react'
import { CheckSquare, X } from 'lucide-react'

interface FloatingBatchBarProps {
  /** 当前选中的项数，为 0 时不渲染 */
  selectedCount: number
  /** 清空所选的回调 */
  onClearSelection: () => void
  /** 量词文案，例如 "道题目"、"张试卷"、"项"，默认为 "项" */
  itemLabel?: string
  /** 额外的操作按钮插槽 */
  children?: React.ReactNode
  /** 是否禁用内部交互 */
  disabled?: boolean
}

/**
 * 列表长滚动时悬浮在视口底部的批量操作工具栏，
 * 支持快捷清空、操作插槽与 Escape 键清空选择。
 */
export function FloatingBatchBar({
  selectedCount,
  onClearSelection,
  itemLabel = '项',
  children,
  disabled = false,
}: FloatingBatchBarProps) {
  // 监听 Escape 键便捷取消勾选；忙碌禁用期间不响应，避免与确认弹窗冲突。
  useEffect(() => {
    if (selectedCount <= 0 || disabled) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClearSelection()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [selectedCount, disabled, onClearSelection])

  if (selectedCount <= 0) return null

  return (
    <aside
      aria-label="批量悬浮操作栏"
      className="fixed bottom-6 left-1/2 z-40 flex max-w-[calc(100vw-2rem)] -translate-x-1/2 flex-wrap items-center gap-3 rounded-2xl border border-slate-700/60 bg-slate-900/95 px-5 py-3 text-white shadow-2xl backdrop-blur-md transition-all duration-200 animate-slide-up md:left-[calc(50%+8rem)]"
    >
      <div className="flex items-center gap-2 text-sm font-medium">
        <span className="flex size-6 items-center justify-center rounded-lg bg-indigo-500/20 text-indigo-400">
          <CheckSquare className="size-4" />
        </span>
        <span>
          已选择 <strong className="font-semibold text-indigo-300">{selectedCount}</strong> {itemLabel}
        </span>
      </div>

      <div className="h-4 w-px bg-slate-700/80" />

      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {children}
        <button
          type="button"
          onClick={onClearSelection}
          disabled={disabled}
          title="按 Esc 亦可取消"
          className="inline-flex items-center gap-1 rounded-xl px-2.5 py-1.5 text-xs font-medium text-slate-300 transition-colors hover:bg-slate-800 hover:text-white disabled:opacity-50"
        >
          <X className="size-3.5" />
          <span>取消选择</span>
        </button>
      </div>
    </aside>
  )
}
