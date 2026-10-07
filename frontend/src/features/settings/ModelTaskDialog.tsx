// 模块职责：前端业务功能模块（frontend/src/features/settings/ModelTaskDialog.tsx）。
/**
 * 模块职责：从设置页查看导入任务进度的弹窗。
 */

'use client'

import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import { getImport, type ImportJobDto } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { JobTimeline } from '@/features/imports/JobTimeline'

/** 渲染任务详情弹窗：加载任务并在打开时接管焦点，关闭后把焦点还给原元素。 */
export function ModelTaskDialog({ taskId, onClose }: { taskId: string; onClose: () => void }) {
  const [job, setJob] = useState<ImportJobDto | null>(null)
  const [error, setError] = useState<string | null>(null)
  const closeButton = useRef<HTMLButtonElement>(null)
  const centerLink = useRef<HTMLAnchorElement>(null)
  useEffect(() => {
    let cancelled = false
    const previous = document.activeElement
    closeButton.current?.focus({ preventScroll: true })
    void getImport(taskId).then((result) => {
      if (!cancelled) setJob(result)
    }).catch((cause) => {
      if (!cancelled) setError(toErrorView(cause).message)
    })
    return () => {
      cancelled = true
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true })
    }
  }, [taskId])
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/40 p-4">
    <section role="dialog" aria-modal="true" aria-label="关联导入任务" className="max-h-[85vh] w-full max-w-xl space-y-4 overflow-y-auto rounded-2xl bg-white p-5 shadow-xl"
      onKeyDown={(event) => {
        if (event.key === 'Escape') { event.preventDefault(); onClose() }
        if (event.key === 'Tab' && event.shiftKey && document.activeElement === closeButton.current) { event.preventDefault(); centerLink.current?.focus() }
        if (event.key === 'Tab' && !event.shiftKey && document.activeElement === centerLink.current) { event.preventDefault(); closeButton.current?.focus() }
      }}>
      <header className="flex items-center justify-between gap-4"><h2 className="text-lg font-semibold">关联导入任务</h2><button ref={closeButton} type="button" onClick={onClose} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">关闭</button></header>
      <p className="break-all text-xs text-slate-500">任务 {taskId} · 只读快照</p>
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : job ? <><h3 className="font-medium">{job.paper_title}</h3><JobTimeline job={job} /></> : <p role="status" className="text-sm text-slate-500">正在读取关联任务…</p>}
      <Link ref={centerLink} href="/imports" className="inline-block text-sm text-blue-700 underline">前往导入中心</Link>
    </section>
  </div>
}
