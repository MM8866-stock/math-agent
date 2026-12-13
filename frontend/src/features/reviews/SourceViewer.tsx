// 模块职责：前端业务功能模块（frontend/src/features/reviews/SourceViewer.tsx）。
/**
 * 模块职责：来源查看器，在 PDF 与 Markdown 两种原文之间切换（含全屏与失败重试）。
 */

'use client'

import Link from 'next/link'
import { useEffect, useRef, useState, type MutableRefObject } from 'react'

import { API_BASE_URL, type ReviewContextDto } from '@/lib/api'
import { useAuth } from '@/lib/auth/AuthProvider'
import type { AiReviewSourceLocateResult } from './aiReviewDisplayModel'


/** 渲染来源查看器：默认优先显示 PDF，加载失败时提示并可切到 Markdown。 */
export function SourceViewer({
  context,
  markdown,
  locateRef,
}: {
  context: ReviewContextDto
  markdown?: string | null
  locateRef?: MutableRefObject<((partIds: string[]) => AiReviewSourceLocateResult) | null>
}) {
  const { checkResourceSession } = useAuth()
  const sectionRef = useRef<HTMLElement>(null)
  const highlightTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [highlighted, setHighlighted] = useState(false)
  const fileId = context.paper.standard_file_id
  const [tab, setTab] = useState<'pdf' | 'markdown'>(fileId ? 'pdf' : 'markdown')
  const [fullScreen, setFullScreen] = useState(false)
  const [pdfFailed, setPdfFailed] = useState(false)
  const [pdfKey, setPdfKey] = useState(0)
  const resolvedMarkdown = markdown === undefined ? extractMarkdown(context.candidate.split_evidence) : markdown
  const page = firstPage(context.source.page_range)
  const pdfUrl = `${API_BASE_URL}/papers/${context.paper.id}/standard-pdf${page ? `#page=${page}` : ''}`
  const sourceUrl = httpSourceUrl(context.paper.source_url)

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current)
    }
  }, [])

  useEffect(() => {
    if (!locateRef) return
    locateRef.current = () => {
      const element = sectionRef.current
      if (element) {
        if (typeof element.scrollIntoView === 'function') {
          element.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        }
        element.focus({ preventScroll: true })
      }
      setHighlighted(true)
      if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current)
      highlightTimerRef.current = setTimeout(() => setHighlighted(false), 1500)

      if (fileId && !pdfFailed) {
        setTab('pdf')
        return { ok: true, message: '已定位到原卷对照区（整卷 PDF 视图）。' }
      }
      if (resolvedMarkdown) {
        setTab('markdown')
        return { ok: false, message: '当前无原图 PDF，已定位到识别文本来源区。' }
      }
      return { ok: false, message: '当前题目缺少可查看的原图或标准 PDF。' }
    }
    return () => {
      locateRef.current = null
    }
  }, [fileId, locateRef, pdfFailed, resolvedMarkdown])

  return (
    <section
      ref={sectionRef}
      tabIndex={-1}
      aria-label="来源对照"
      className={`${fullScreen ? 'fixed inset-4 z-40 shadow-2xl' : 'min-h-[42rem] xl:sticky xl:top-6 xl:h-[calc(100vh-3rem)]'} flex min-w-0 flex-col rounded-xl border bg-white p-4 outline-none transition-shadow lg:overflow-hidden ${highlighted ? 'border-indigo-400 ring-2 ring-indigo-500/40' : 'border-slate-200'}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">原卷对照</h2>
          <p className="mt-1 text-xs text-slate-500">{context.paper.paper_title} · {formatPageRange(context.source.page_range)}{context.candidate.question_no ? ` · 原卷第 ${context.candidate.question_no} 题` : ''}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {sourceUrl ? <a href={sourceUrl} target="_blank" rel="noopener noreferrer" className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium">打开采集原页</a> : null}
          {fileId ? <a href={pdfUrl} target="_blank" rel="noreferrer" className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium">单独打开原卷</a> : null}
          <button type="button" onClick={() => setFullScreen((value) => !value)} className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium">
            {fullScreen ? '退出全屏' : '全屏查看'}
          </button>
        </div>
      </div>

      <div className="mt-4 flex gap-2" role="tablist" aria-label="来源格式">
        <button type="button" role="tab" aria-selected={tab === 'pdf'} onClick={() => setTab('pdf')} className={`rounded-lg px-3 py-2 text-sm ${tab === 'pdf' ? 'bg-slate-950 text-white' : 'border border-slate-300'}`}>原卷 PDF</button>
        <button type="button" role="tab" aria-selected={tab === 'markdown'} onClick={() => setTab('markdown')} className={`rounded-lg px-3 py-2 text-sm ${tab === 'markdown' ? 'bg-slate-950 text-white' : 'border border-slate-300'}`}>识别文本</button>
      </div>

      <div className="mt-4 min-h-72 flex-1 overflow-auto rounded-lg bg-slate-50 p-2">
        {tab === 'markdown' ? (
          resolvedMarkdown ? <pre className="whitespace-pre-wrap p-2 text-sm leading-7 text-slate-800">{resolvedMarkdown}</pre> : <SourceUnavailable context={context} />
        ) : fileId && !pdfFailed ? (
          <iframe
            key={pdfKey}
            title="试卷 PDF"
            src={pdfUrl}
            onLoad={checkResourceSession}
            onError={() => { setPdfFailed(true); checkResourceSession() }}
            className="h-full min-h-[36rem] w-full rounded-md bg-white"
          />
        ) : (
          <div className="flex min-h-64 flex-col items-center justify-center gap-3 text-center">
            <p className="text-sm text-slate-600">{fileId ? 'PDF 加载失败，编辑内容已保留。' : '这份试卷暂时没有可查看的标准 PDF。'}</p>
            {fileId ? (
              <button type="button" onClick={() => { checkResourceSession(); setPdfFailed(false); setPdfKey((value) => value + 1) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">重试来源</button>
            ) : null}
            <Link href={`/papers/${context.paper.id}`} className="text-sm font-medium text-slate-900 underline">查看任务详情</Link>
          </div>
        )}
      </div>

      {tab === 'pdf' && fileId && !pdfFailed ? <p className="mt-2 text-xs text-slate-600">PDF 无法显示？ <button type="button" className="underline" onClick={() => { checkResourceSession(); setPdfKey((value) => value + 1) }}>检查登录状态并重试</button></p> : null}
      <div className="mt-3 flex flex-wrap gap-2 text-xs text-slate-500">
        {context.source.block_ids?.map((blockId) => <span key={blockId} className="rounded-full bg-amber-50 px-2 py-1 text-amber-800">证据块 {blockId}</span>)}
        {context.source.markdown_span ? <span className="rounded-full bg-slate-100 px-2 py-1">Markdown 区间已定位</span> : null}
      </div>
    </section>
  )
}

function SourceUnavailable({ context }: { context: ReviewContextDto }) {
  return (
    <div className="flex min-h-64 flex-col items-center justify-center gap-3 text-center">
      <p className="text-sm text-slate-600">Markdown 来源片段不可用，编辑内容不会丢失。</p>
      <Link href={`/papers/${context.paper.id}`} className="text-sm font-medium text-slate-900 underline">查看任务详情</Link>
    </div>
  )
}

function extractMarkdown(evidence: unknown) {
  if (!evidence || typeof evidence !== 'object') return null
  const value = (evidence as Record<string, unknown>).content_markdown
  return typeof value === 'string' && value.trim() ? value : null
}

function formatPageRange(value: ReviewContextDto['source']['page_range']) {
  if (Array.isArray(value)) return value.length ? `第 ${value.join('、')} 页` : '页码未知'
  if (value && typeof value === 'object') {
    const start = value.start
    const end = value.end
    if (typeof start === 'number' && typeof end === 'number') return start === end ? `第 ${start} 页` : `第 ${start}–${end} 页`
  }
  return '页码未知'
}

function firstPage(value: ReviewContextDto['source']['page_range']) {
  if (Array.isArray(value)) return value.find((page) => typeof page === 'number' && page > 0) ?? null
  if (value && typeof value === 'object' && 'start' in value) {
    const start = value.start
    return typeof start === 'number' && start > 0 ? start : null
  }
  return null
}

function httpSourceUrl(value: string | null) {
  if (!value) return null
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null
  } catch {
    return null
  }
}
