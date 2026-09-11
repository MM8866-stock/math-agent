'use client'

import Link from 'next/link'
import { useState } from 'react'

import { API_BASE_URL, type ReviewContextDto } from '@/lib/api'
import { SafeModelPreview } from '@/features/settings/SafeModelPreview'
import { QuestionFigures } from '@/components/QuestionContent'
import { SplitSourceEvidence } from './SplitSourceEvidence'


export function SourceViewer({ context }: { context: ReviewContextDto }) {
  const [tab, setTab] = useState<'pdf' | 'markdown'>('markdown')
  const [fullScreen, setFullScreen] = useState(false)
  const [pdfFailed, setPdfFailed] = useState(false)
  const [pdfKey, setPdfKey] = useState(0)
  const markdown = extractMarkdown(context.candidate.split_evidence)
  const fileId = context.paper.standard_file_id
  const evidence = context.candidate.split_evidence
  const llm = evidence?.strategy === 'llm'

  return (
    <section
      aria-label="来源对照"
      className={`${fullScreen ? 'fixed inset-4 z-40 shadow-2xl' : 'min-h-0'} flex flex-col rounded-xl border border-slate-200 bg-white p-4 lg:overflow-hidden`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold text-slate-950">来源对照</h2>
          {llm ? <p className="mt-2 text-xs font-medium text-amber-800">LLM 来源 · 必须人工确认原文覆盖与答案关联</p> : null}
          <p className="mt-1 text-xs text-slate-500">{context.paper.paper_title} · {formatPageRange(context.source.page_range)}</p>
        </div>
        <button type="button" onClick={() => setFullScreen((value) => !value)} className="rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium">
          {fullScreen ? '退出全屏' : '全屏查看'}
        </button>
      </div>

      <div className="mt-4 flex gap-2" role="tablist" aria-label="来源格式">
        <button type="button" role="tab" aria-selected={tab === 'markdown'} onClick={() => setTab('markdown')} className={`rounded-lg px-3 py-2 text-sm ${tab === 'markdown' ? 'bg-slate-950 text-white' : 'border border-slate-300'}`}>Markdown</button>
        <button type="button" role="tab" aria-selected={tab === 'pdf'} onClick={() => setTab('pdf')} className={`rounded-lg px-3 py-2 text-sm ${tab === 'pdf' ? 'bg-slate-950 text-white' : 'border border-slate-300'}`}>PDF</button>
      </div>

      <div className="mt-4 min-h-72 flex-1 overflow-auto rounded-lg bg-slate-50 p-4">
        {tab === 'markdown' ? (
          markdown ? <><SafeModelPreview content={markdown} limits={{ maxNodes: 2500 }} />
            {llm ? <QuestionFigures value={context.candidate.figures} resolveUrl={(figure) => `${API_BASE_URL}/question-candidates/${encodeURIComponent(context.candidate.id)}/figures/${encodeURIComponent(figure.artifactId)}`} /> : null}
          </> : <SourceUnavailable context={context} />
        ) : fileId && !pdfFailed ? (
          <iframe
            key={pdfKey}
            title="试卷 PDF"
            src={`${API_BASE_URL}/papers/${context.paper.id}/standard-pdf`}
            onError={() => setPdfFailed(true)}
            className="h-full min-h-[32rem] w-full rounded-md bg-white"
          />
        ) : (
          <div className="flex min-h-64 flex-col items-center justify-center gap-3 text-center">
            <p className="text-sm text-slate-600">{fileId ? 'PDF 加载失败，编辑内容已保留。' : '这份试卷暂时没有可查看的标准 PDF。'}</p>
            {fileId ? (
              <button type="button" onClick={() => { setPdfFailed(false); setPdfKey((value) => value + 1) }} className="rounded-lg border border-slate-300 px-3 py-2 text-sm">重试来源</button>
            ) : null}
            <Link href={`/papers/${context.paper.id}`} className="text-sm font-medium text-slate-900 underline">查看任务详情</Link>
          </div>
        )}
      </div>

      {llm ? <SplitSourceEvidence key={context.candidate.id} candidateId={context.candidate.id}
        excludedCount={Array.isArray(evidence?.excluded_ranges) ? evidence.excluded_ranges.length : 0}
        unmatchedCount={Array.isArray(evidence?.unmatched_answer_ranges) ? evidence.unmatched_answer_ranges.length : 0} /> : null}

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
