// 模块职责：按正式题和试卷题次查看留存原图或结构化答案与解析。
'use client'

import { ChevronDown, Plus } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ContentProvenance } from '@/components/ContentProvenance'
import { QuestionFigures, questionFigures } from '@/components/QuestionContent'
import { questionPresentation } from '@/components/QuestionPresentation'
import { API_BASE_URL, getQuestionSolutionSources, type QuestionDto, type QuestionSolutionSourcesDto } from '@/lib/api'
import { useAuth } from '@/lib/auth/AuthProvider'

export const solutionViews = [
  { value: 'original', label: '原解析（组卷网）' },
  { value: 'ai', label: 'AI 生成解析' },
] as const

export interface SolutionEntry {
  fromPaperId?: string
  solutionSourceId?: string
  sourceOrder?: string
  solutionView?: (typeof solutionViews)[number]['value']
}

type Sources = QuestionSolutionSourcesDto['items']

function initialSource(entry: SolutionEntry, items: Sources) {
  // 只有题库直接进入才默认选第一张。缺失或过期的来源不能靠题序推断。
  if (!entry.fromPaperId && !entry.solutionView && entry.solutionSourceId === undefined && entry.sourceOrder === undefined) {
    return items[0]
  }
  return items.find((item) => item.id === entry.solutionSourceId &&
    item.paper_id === entry.fromPaperId && String(item.source_order) === entry.sourceOrder)
}

export function SolutionViews({ question, entry, onAddAnswer }: {
  question: QuestionDto; entry: SolutionEntry; onAddAnswer: () => void
}) {
  const [expanded, setExpanded] = useState(Boolean(entry.solutionView))
  const [sources, setSources] = useState<QuestionSolutionSourcesDto | null>(null)
  const [failed, setFailed] = useState(false)
  const [view, setView] = useState(entry.solutionView)
  const [selectedId, setSelectedId] = useState<string>()
  const hasFigure = questionFigures(question.figures).some((figure) => figure.role === 'solution')
  const hasContent = hasFigure || [question.answer_text, question.analysis_text, question.solution_text, question.key_point_text]
    .some((text) => text?.trim())

  // 仅无结构化解答时提前确认是否还有原图。正文和图片仍需展开才展示。
  const checkSource = expanded || !hasContent
  useEffect(() => {
    if (!checkSource || sources || failed) return
    const controller = new AbortController()
    const { signal } = controller
    void getQuestionSolutionSources(question.id, signal).then((result) => {
      if (!signal.aborted) setSources(result)
    }).catch(() => {
      if (!signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [checkSource, sources, failed, question.id])

  if (!hasContent && !entry.solutionView) {
    if (failed) return <Retry message="解析来源加载失败" onRetry={() => setFailed(false)} />
    if (!sources) return <p role="status" className="text-sm text-slate-500">正在确认解析来源…</p>
    if (!sources.items.length) {
      return (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <h2 className="flex flex-wrap items-center gap-2 font-semibold sm:gap-4">
            答案与解析<span className="font-normal text-slate-500">暂未收录</span>
          </h2>
          <button type="button" onClick={onAddAnswer} className="inline-flex items-center gap-1 py-1 font-medium text-blue-700 hover:underline">
            <Plus size={16} />补充答案与解析
          </button>
        </div>
      )
    }
  }

  const activeView = view ?? (sources?.items.length ? 'original' : 'ai')
  return (
    <>
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}
        className="inline-flex items-center gap-2 py-1 text-sm font-semibold text-slate-800 hover:text-blue-700"
      >
        {expanded ? '收起答案与解析' : '展开答案与解析'}
        <ChevronDown size={16} className={expanded ? 'rotate-180' : ''} />
      </button>
      {expanded && (
        <div className="mt-4 space-y-3">
          {failed ? (
            <Retry message="解析来源加载失败" onRetry={() => setFailed(false)} />
          ) : !sources ? (
            <p role="status" className="text-sm text-slate-500">正在加载解析来源…</p>
          ) : !sources.has_zjw_annotated_source ? (
            <StructuredSolution question={question} annotated={false} hasFigure={hasFigure} />
          ) : (
            <>
              <div className="flex flex-wrap gap-2">
                {solutionViews.map(({ value, label }) => (
                  <button
                    key={value}
                    type="button"
                    aria-pressed={activeView === value}
                    onClick={() => setView(value)}
                    className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 aria-pressed:border-slate-950 aria-pressed:bg-slate-950 aria-pressed:text-white"
                  >
                    {label}
                  </button>
                ))}
              </div>
              {activeView === 'ai' ? (
                <StructuredSolution question={question} annotated hasFigure={hasFigure} />
              ) : (
                <OriginalSolution
                  questionId={question.id}
                  entry={entry}
                  items={sources.items}
                  sourceId={selectedId}
                  onSelect={setSelectedId}
                />
              )}
            </>
          )}
        </div>
      )}
    </>
  )
}

function OriginalSolution({ questionId, entry, items, sourceId, onSelect }: {
  questionId: string
  entry: SolutionEntry
  items: Sources
  sourceId?: string
  onSelect: (id: string) => void
}) {
  if (!items.length) return <p className="text-sm text-slate-500">未留存原图</p>
  const initial = initialSource(entry, items)
  const selected = sourceId ? items.find((item) => item.id === sourceId) : initial
  return (
    <div className="min-w-0 space-y-3">
      {items.length > 1 || !initial ? (
        <select
          aria-label="原解析来源"
          value={selected?.id ?? ''}
          onChange={(event) => onSelect(event.target.value)}
          className="max-w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
        >
          {!selected && <option value="" disabled>选择原解析来源</option>}
          {items.map((item) => (
            <option key={item.id} value={item.id}>
              {item.paper_title} · 原卷题号 {item.question_no || '未标注'} · 题序 {item.source_order}
            </option>
          ))}
        </select>
      ) : null}
      {selected ? (
        <OriginalImage key={selected.id} questionId={questionId} sourceId={selected.id} />
      ) : (
        <p className="text-sm text-slate-500">{entry.solutionSourceId ? '原解析来源不可用' : '未留存原图'}</p>
      )}
    </div>
  )
}

function OriginalImage({ questionId, sourceId }: { questionId: string; sourceId: string }) {
  const { checkResourceSession } = useAuth()
  const [failed, setFailed] = useState(false)
  const [zoomed, setZoomed] = useState(false)
  if (failed) return <Retry message="原图加载失败" onRetry={() => setFailed(false)} />
  return (
    <div className="space-y-2">
      <button
        type="button"
        aria-pressed={zoomed}
        onClick={() => setZoomed(!zoomed)}
        className="rounded-md border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
      >
        {zoomed ? '适应宽度' : '放大原图'}
      </button>
      <div tabIndex={0} role="region" aria-label="原解析图片" className="max-w-full overflow-x-auto rounded-lg border border-slate-200">
        {/* eslint-disable-next-line @next/next/no-img-element -- 私有 PNG 由同源接口鉴权，保留原图尺寸与格式。 */}
        <img
          src={`${API_BASE_URL}/questions/${encodeURIComponent(questionId)}/solution-sources/${encodeURIComponent(sourceId)}/image`}
          alt="组卷网原解析"
          className={zoomed ? 'h-auto min-w-[200%] max-w-none' : 'mx-auto h-auto max-w-full'}
          onError={() => {
            setFailed(true)
            checkResourceSession()
          }}
        />
      </div>
    </div>
  )
}

function Retry({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <p role="alert" className="text-sm text-amber-800">
      {message}。<button type="button" onClick={onRetry} className="underline">重试</button>
    </p>
  )
}

function StructuredSolution({ question, annotated, hasFigure }: { question: QuestionDto; annotated: boolean; hasFigure: boolean }) {
  const answer = question.answer_text?.trim()
  const analysis = question.analysis_text?.trim()
  const solution = question.solution_text?.trim()
  const keyPoint = question.key_point_text?.trim()
  const layout = questionPresentation(question, {
    resolveUrl: (figure) => `${API_BASE_URL}/questions/${question.id}/figures/${figure.artifactId}`,
  })
  if (!answer && !analysis && !solution && !keyPoint && !hasFigure) {
    if (!annotated) return <p className="text-sm text-slate-500">暂未收录答案与解析</p>
    return <p className="text-sm text-slate-500">暂无 AI 生成解析</p>
  }
  const containerClass = answer && (solution || hasFigure) && !analysis && !keyPoint ? 'grid gap-4 md:grid-cols-2' : 'grid gap-4'
  return (
    <div className={containerClass}>
      {answer && (
        <div className="min-w-0 rounded-lg bg-slate-50 p-4">
          <h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">
            答案{!annotated && <ContentProvenance provenance={question.content_provenance?.answer} />}
          </h2>
          {layout.render('answer_text', '暂无答案', 'mt-2 text-sm')}
        </div>
      )}
      {analysis ? (
        <div className="min-w-0 rounded-lg bg-slate-50 p-4">
          <h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">
            分析{!annotated && <ContentProvenance provenance={question.content_provenance?.analysis} />}
          </h2>
          {layout.render('analysis_text', '', 'mt-2 text-sm')}
        </div>
      ) : null}
      {(solution || hasFigure) && (
        <div className="min-w-0 rounded-lg bg-slate-50 p-4">
          <h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">
            解析{!annotated && <ContentProvenance provenance={question.content_provenance?.solution} />}
          </h2>
          {solution && layout.render('solution_text', '', 'mt-2 text-sm')}
          <QuestionFigures
            value={layout.remaining}
            role="solution"
            label="解析配图"
            imageLabel={annotated ? '解析配图' : undefined}
            resolveUrl={(figure) => `${API_BASE_URL}/questions/${question.id}/figures/${figure.artifactId}`}
          />
        </div>
      )}
      {keyPoint ? (
        <div className="min-w-0 rounded-lg bg-slate-50 p-4">
          <h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">
            点睛{!annotated && <ContentProvenance provenance={question.content_provenance?.key_point} />}
          </h2>
          {layout.render('key_point_text', '', 'mt-2 text-sm')}
        </div>
      ) : null}
    </div>
  )
}
