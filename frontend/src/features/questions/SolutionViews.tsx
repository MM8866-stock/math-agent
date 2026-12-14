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
  const content = solutionFields(question)
  const hasContent = hasFigure || content.length > 0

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

  const hasOriginal = Boolean(sources?.items.length) || content.some((item) => item.group === 'original')
  const hasAI = content.some((item) => item.group === 'ai')
  const activeView = view ?? (hasOriginal ? 'original' : hasAI ? 'ai' : undefined)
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
          ) : sources.has_zjw_annotated_source ? (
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
              {activeView === 'original' && (
                <OriginalSolution
                  questionId={question.id}
                  entry={entry}
                  items={sources.items}
                  sourceId={selectedId}
                  onSelect={setSelectedId}
                />
              )}
            </>
          ) : null}
          {sources && !sources.has_zjw_annotated_source && !hasContent && (
            <p className="text-sm text-slate-500">暂未收录答案与解析</p>
          )}
          {(sources || failed) && (
            <StructuredSolution
              question={question}
              content={content}
              annotated={Boolean(sources?.has_zjw_annotated_source)}
              view={sources?.has_zjw_annotated_source ? activeView : undefined}
            />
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

const fields = [
  ['answer', 'answer_text', '答案'],
  ['analysis', 'analysis_text', '思路'],
  ['solution', 'solution_text', '详解'],
  ['key_point', 'key_point_text', '点睛'],
] as const

function solutionFields(question: QuestionDto) {
  return fields.flatMap(([key, field, label]) => {
    if (!question[field]?.trim()) return []
    const entry = question.content_provenance?.[key]
    // 后端已校验字段哈希。历史数据缺少来源证据时，不根据试卷类型或正文推断。
    const provenance = typeof entry?.content_hash === 'string' && entry.content_hash.trim() ? entry : null
    const source = provenance?.source
    const group = source === 'original' ? 'original' : source === 'ai_generated' ? 'ai' : 'other'
    return [{ field, label, group, provenance }]
  })
}

function StructuredSolution({ question, content, view, annotated }: {
  question: QuestionDto
  content: ReturnType<typeof solutionFields>
  view?: SolutionEntry['solutionView']
  annotated: boolean
}) {
  const resolveUrl = (figure: { artifactId: string }) => `${API_BASE_URL}/questions/${question.id}/figures/${figure.artifactId}`
  const layout = questionPresentation(question, { resolveUrl })
  const groups = [
    ['ai', 'AI 自动生成解析'],
    ['original', '原解析（原文识别）'],
    ['other', '其他解答'],
  ] as const
  return (
    <>
      {groups.map(([group, title]) => {
        if (view && group !== view && group !== 'other') return null
        const items = content.filter((item) => item.group === group)
        if (!items.length) {
          return group === 'ai' && view === 'ai'
            ? <p key={group} className="text-sm text-slate-500">暂无 AI 生成解析</p> : null
        }
        return (
          <section key={group} aria-label={title} className="min-w-0 space-y-2">
            <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
            <div className="divide-y divide-slate-200 rounded-lg bg-slate-50 px-4">
              {items.map(({ field, label, provenance }) => (
                <div key={field} className="min-w-0 py-3">
                  <h4 className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-700">
                    {label}
                    {group === 'other' && provenance?.source !== 'human'
                      ? <span className="text-xs font-normal text-slate-500">来源未知</span>
                      : <ContentProvenance provenance={provenance} />}
                  </h4>
                  {layout.render(field, '', 'mt-2 text-sm')}
                </div>
              ))}
            </div>
          </section>
        )
      })}
      <QuestionFigures
        value={layout.remaining}
        role="solution"
        label="解析配图"
        imageLabel={annotated ? '解析配图' : undefined}
        resolveUrl={resolveUrl}
      />
    </>
  )
}
