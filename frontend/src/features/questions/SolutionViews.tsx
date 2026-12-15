// 模块职责：按正式题和试卷题次查看留存原图或结构化答案与解析。
'use client'

import { ChevronDown } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ContentProvenance } from '@/components/ContentProvenance'
import { QuestionFigures, questionFigures } from '@/components/QuestionContent'
import { questionPresentation } from '@/components/QuestionPresentation'
import { API_BASE_URL, getQuestionSolutionSources, type QuestionDto, type QuestionSolutionSourcesDto } from '@/lib/api'
import { useAuth } from '@/lib/auth/AuthProvider'
import { ImportedPilotSolution } from './ImportedPilotSolution'
import { QuestionProcessingPanel } from './QuestionProcessingPanel'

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
  // 只有未指定任何来源上下文时默认选第一张；AI 入口也要能切回原解析。
  if (!entry.fromPaperId && entry.solutionSourceId === undefined && entry.sourceOrder === undefined) {
    return items[0]
  }
  return items.find((item) => item.id === entry.solutionSourceId &&
    item.paper_id === entry.fromPaperId && String(item.source_order) === entry.sourceOrder)
}

export function SolutionViews({ question, entry, onQuestionChanged, metadataActive, onActiveChange, metadataActionsRef }: {
  metadataActive: boolean; onActiveChange: (active: boolean) => void; metadataActionsRef: (element: HTMLDivElement | null) => void
  question: QuestionDto; entry: SolutionEntry; onQuestionChanged: () => Promise<void>
}) {
  const [selection, setSelection] = useState<SolutionEntry['solutionView'] | 'closed'>()
  const defaultView = entry.solutionView ?? (question.pilot_solution ? 'ai' : undefined)
  const view = selection === undefined ? defaultView : selection === 'closed' ? undefined : selection
  const [sources, setSources] = useState<QuestionSolutionSourcesDto | null>(null)
  const [failed, setFailed] = useState(false)
  const [selectedId, setSelectedId] = useState<string>()

  useEffect(() => {
    if (view !== 'original' || sources || failed) return
    const controller = new AbortController()
    const { signal } = controller
    void getQuestionSolutionSources(question.id, signal).then((result) => {
      if (!signal.aborted) setSources(result)
    }).catch(() => {
      if (!signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [view, sources, failed, question.id])

  return (
    <>
      <div className="grid grid-cols-[auto_auto] gap-2 sm:inline-grid">
        {solutionViews.map(({ value }) => (
          <button
            key={value}
            type="button"
            aria-expanded={view === value}
            aria-pressed={view === value}
            onClick={() => {
              setSelection(view === value ? 'closed' : value)
            }}
            className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-300 px-2 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 aria-pressed:border-blue-700 aria-pressed:bg-blue-50 aria-pressed:text-blue-800 sm:px-4"
          >
            {value === 'original' ? '原始答案与解析' : 'AI 自动生成'}
            <ChevronDown aria-hidden size={16} className={view === value ? 'rotate-180' : ''} />
          </button>
        ))}
      </div>
      {view === 'original' && (
        <div className="mt-4 space-y-3">
          {failed ? (
            <Retry message="解析来源加载失败" onRetry={() => setFailed(false)} />
          ) : !sources ? (
            <p role="status" className="text-sm text-slate-500">正在加载解析来源…</p>
          ) : sources.has_zjw_annotated_source ? (
            <OriginalSolution
              questionId={question.id}
              entry={entry}
              items={sources.items}
              sourceId={selectedId}
              onSelect={setSelectedId}
            />
          ) : null}
          <StructuredSolution question={question} view={view} sources={sources} />
        </div>
      )}
      {view === 'ai' && question.pilot_solution ? <ImportedPilotSolution pilot={question.pilot_solution} /> : null}
      <QuestionProcessingPanel question={question} onQuestionChanged={onQuestionChanged}
        expanded={view === 'ai'} onExpand={() => setSelection('ai')} metadataActive={metadataActive}
        onActiveChange={onActiveChange} metadataActionsRef={metadataActionsRef}>
        {(appliedFields) => view === 'ai' && <StructuredSolution question={question} view={view} sources={sources} exclude={appliedFields} />}
      </QuestionProcessingPanel>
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

function StructuredSolution({ question, view, sources, exclude }: {
  question: QuestionDto
  view: NonNullable<SolutionEntry['solutionView']>
  sources: QuestionSolutionSourcesDto | null
  exclude?: string[]
}) {
  const content = solutionFields(question).filter(({ group, field }) => view === 'ai' ? group === 'ai' && !exclude?.includes(field) : group !== 'ai')
  if (view === 'ai' && !content.length) return null
  const resolveUrl = (figure: { artifactId: string }) => `${API_BASE_URL}/questions/${question.id}/figures/${figure.artifactId}`
  const layout = questionPresentation(question, { resolveUrl })
  const groups = [
    ['ai', '历史 AI 解答'],
    ['original', '原解析（原文识别）'],
    ['other', '其他解答'],
  ] as const
  if (!content.length && sources && !sources.has_zjw_annotated_source && !questionFigures(layout.remaining).some((figure) => figure.role === 'solution')) {
    return <p className="text-sm text-slate-500">暂未收录原始答案与解析</p>
  }
  return (
    <>
      {groups.map(([group, title]) => {
        const items = content.filter((item) => item.group === group)
        if (!items.length) return null
        return (
          <section key={group} aria-label={title} className="min-w-0 space-y-2">
            <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
            {group === 'ai' && <p className="text-xs text-slate-500">以下为题库中保留的上次解答，请结合当前题面核对。</p>}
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
      {view === 'original' && (
        <QuestionFigures
          value={layout.remaining}
          role="solution"
          label="解析配图"
          imageLabel="解析配图"
          resolveUrl={resolveUrl}
        />
      )}
    </>
  )
}
