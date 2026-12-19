// 模块职责：按正式题和试卷题次查看 AI 解答、留存原图、结构化原卷答案与解析及并排对照视图。
'use client'

import { BookOpen, Columns2, Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ContentProvenance } from '@/components/ContentProvenance'
import { QuestionFigures, questionFigures } from '@/components/QuestionContent'
import { questionPresentation } from '@/components/QuestionPresentation'
import { API_BASE_URL, getQuestionSolutionSources, type ProcessingFeatureCardDto, type QuestionDto, type QuestionSolutionSourcesDto } from '@/lib/api'
import { useAuth } from '@/lib/auth/AuthProvider'
import { supportsAiSolution } from '@/lib/subjects'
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

type ActiveSolutionView = NonNullable<SolutionEntry['solutionView']> | 'compare'
type Sources = QuestionSolutionSourcesDto['items']

interface SolutionViewsProps {
  allowAiSolution?: boolean
  onDecidingChange?: (deciding: boolean) => void
  onFeatureCard?: (card: ProcessingFeatureCardDto | undefined) => void
  metadataActive: boolean
  onActiveChange: (active: boolean) => void
  question: QuestionDto
  entry: SolutionEntry
  onQuestionChanged: () => Promise<void>
}

function initialSource(entry: SolutionEntry, items: Sources) {
  // 只有未指定任何来源上下文时默认选第一张；AI 入口也要能切回原解析。
  if (!entry.fromPaperId && entry.solutionSourceId === undefined && entry.sourceOrder === undefined) {
    return items[0]
  }
  return items.find((item) => (entry.solutionSourceId === undefined || item.id === entry.solutionSourceId) &&
    item.paper_id === entry.fromPaperId && String(item.source_order) === entry.sourceOrder)
}

function tabButtonClass(active: boolean) {
  return `-mb-px inline-flex min-h-[54px] cursor-pointer items-center gap-1.5 whitespace-nowrap border-b-[3px] text-[15px] font-semibold transition-colors sm:min-h-[58px] sm:text-base ${
    active ? 'border-[#00786c] text-[#00786c]' : 'border-transparent hover:text-[#00786c]'
  }`
}

/** 按题目与来源上下文隔离解析页签、原图选择和来源加载状态，防止切题串显。 */
export function SolutionViews(props: SolutionViewsProps) {
  const scopeKey = JSON.stringify([
    props.question.id,
    props.entry.fromPaperId ?? null,
    props.entry.sourceOrder ?? null,
    props.entry.solutionSourceId ?? null,
    props.entry.solutionView ?? null,
  ])
  return <SolutionViewsSession key={scopeKey} {...props} />
}

function SolutionViewsSession({ allowAiSolution, question, entry, onQuestionChanged, metadataActive, onActiveChange, onFeatureCard, onDecidingChange }: SolutionViewsProps) {
  const allowAi = allowAiSolution ?? supportsAiSolution(question.subject)
  const [selection, setSelection] = useState<ActiveSolutionView>()
  const view: ActiveSolutionView = allowAi ? (selection ?? entry.solutionView ?? 'ai') : 'original'
  const showAi = allowAi && (view === 'ai' || view === 'compare')
  const showOriginal = !allowAi || view === 'original' || view === 'compare'
  const isCompare = allowAi && view === 'compare'
  const [headerAction, setHeaderAction] = useState<HTMLDivElement | null>(null)
  const [sources, setSources] = useState<QuestionSolutionSourcesDto | null>(null)
  const [failed, setFailed] = useState(false)
  const [selectedId, setSelectedId] = useState<string>()

  useEffect(() => {
    if (!showOriginal || sources || failed) return
    const controller = new AbortController()
    const { signal } = controller
    void getQuestionSolutionSources(question.id, signal).then((result) => {
      if (!signal.aborted) setSources(result)
    }).catch(() => {
      if (!signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [showOriginal, sources, failed, question.id])

  const original = question.paper_original ?? question
  const selected = sources && (selectedId ? sources.items.find((item) => item.id === selectedId) : initialSource(entry, sources.items))
  const matchesEntry = selected
    ? selected.paper_id === entry.fromPaperId && String(selected.source_order) === entry.sourceOrder
    : !selectedId
  const originalFields = solutionFields(original).filter(({ group }) => group !== 'ai')
  const originalTabLabel = originalFields.some(({ group }) => group === 'other') ? '题库解析' : '原卷解析'

  return (
    <section aria-label="解答与解析" className="@container min-w-0 rounded-[15px] border border-[#dee6e9] bg-white shadow-[0_2px_4px_rgba(23,58,71,0.02)]">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-[#dee6e9] px-5 text-[#627585] sm:gap-x-6 sm:px-6">
        {allowAi ? (
          <>
            <button
              type="button"
              aria-pressed={view === 'ai'}
              onClick={() => setSelection('ai')}
              className={tabButtonClass(view === 'ai')}
            >
              <Sparkles size={16} />AI 解答
            </button>
            <button
              type="button"
              aria-pressed={view === 'original'}
              onClick={() => setSelection('original')}
              className={tabButtonClass(view === 'original')}
            >
              <BookOpen size={16} />{originalTabLabel}
            </button>
            <button
              type="button"
              aria-pressed={isCompare}
              onClick={() => setSelection('compare')}
              className={tabButtonClass(isCompare)}
            >
              <Columns2 size={16} />对照
            </button>
            <div ref={setHeaderAction} className="ml-auto flex items-center py-2" />
          </>
        ) : (
          <h2 className="-mb-px inline-flex min-h-[54px] items-center gap-1.5 whitespace-nowrap border-b-[3px] border-[#00786c] text-[15px] font-semibold text-[#00786c] sm:min-h-[58px] sm:text-base">
            <BookOpen size={16} />{originalTabLabel}
          </h2>
        )}
      </div>

      <div
        className={isCompare
          ? 'grid min-w-0 grid-cols-1 items-start gap-5 p-5 sm:p-6 @min-[640px]:grid-cols-2 @min-[640px]:gap-6'
          : 'min-w-0 p-5 sm:p-6'}
      >
        {allowAi ? (
          <div className="min-w-0">
            {isCompare ? (
              <h2 className="mb-3 flex items-center gap-1.5 text-sm font-semibold text-[#00786c]">
                <Sparkles size={15} />AI 解答
              </h2>
            ) : null}
            <QuestionProcessingPanel
              question={question}
              onQuestionChanged={onQuestionChanged}
              expanded={showAi}
              onExpand={() => setSelection((current) => (current ?? entry.solutionView ?? 'ai') === 'compare' ? 'compare' : 'ai')}
              metadataActive={metadataActive}
              onActiveChange={onActiveChange}
              onDecidingChange={onDecidingChange}
              onFeatureCard={onFeatureCard}
              headerActionTarget={headerAction}
            >
              {(appliedFields, hasFormalCard) => showAi && (
                <>
                  {!hasFormalCard && question.pilot_solution ? <ImportedPilotSolution pilot={question.pilot_solution} /> : null}
                  <StructuredSolution question={question} view="ai" sources={sources} exclude={appliedFields} />
                </>
              )}
            </QuestionProcessingPanel>
          </div>
        ) : null}

        {showOriginal && (
          <section
            aria-label={originalTabLabel}
            className={`question-math-layout min-w-0 space-y-5 text-[15px] leading-[1.9] text-[#192d3d] [overflow-wrap:anywhere] sm:text-base ${
              isCompare ? 'border-t border-[#dee6e9] pt-5 @min-[640px]:border-t-0 @min-[640px]:border-l @min-[640px]:pt-0 @min-[640px]:pl-6' : ''
            }`}
          >
            {isCompare ? (
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-[#192d3d]">
                <BookOpen size={15} className="text-[#00786c]" />{originalTabLabel}
              </h2>
            ) : null}
            {failed ? (
              <Retry message="解析来源加载失败" onRetry={() => setFailed(false)} />
            ) : !sources ? (
              <p role="status" className="text-sm text-[#627585]">正在加载解析来源…</p>
            ) : sources.has_zjw_annotated_source ? (
              <OriginalSolution
                questionId={question.id}
                entry={entry}
                items={sources.items}
                sourceId={selectedId}
                onSelect={setSelectedId}
              />
            ) : null}
            {(!selected || matchesEntry || (question.paper_count === 1 && !entry.fromPaperId)) && (
              <StructuredSolution question={original} view="original" sources={sources} />
            )}
          </section>
        )}
      </div>
    </section>
  )
}

function OriginalSolution({ questionId, entry, items, sourceId, onSelect }: {
  questionId: string
  entry: SolutionEntry
  items: Sources
  sourceId?: string
  onSelect: (id: string) => void
}) {
  if (!items.length) return <p className="text-sm text-[#627585]">未留存原图</p>
  const initial = initialSource(entry, items)
  const selected = sourceId ? items.find((item) => item.id === sourceId) : initial
  return (
    <div className="min-w-0 space-y-3">
      {items.length > 1 || !initial ? (
        <select
          aria-label="原解析来源"
          value={selected?.id ?? ''}
          onChange={(event) => onSelect(event.target.value)}
          className="max-w-full rounded-lg border border-[#d9e3e7] bg-white px-3 py-2 text-sm text-[#192d3d]"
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
        <p className="text-sm text-[#627585]">{entry.solutionSourceId ? '原解析来源不可用' : '未留存原图'}</p>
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
        className="rounded-lg border border-[#d9e3e7] bg-white px-3 py-1.5 text-xs font-medium text-[#192d3d] hover:border-[#00786c] hover:text-[#00786c]"
      >
        {zoomed ? '适应宽度' : '放大原图'}
      </button>
      <div tabIndex={0} role="region" aria-label="原解析图片" className="max-w-full overflow-x-auto rounded-lg border border-[#dee6e9]">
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
    <p role="alert" className="rounded-lg bg-[#fff3e3] px-3.5 py-2.5 text-sm text-[#965317]">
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

type SolutionContent = NonNullable<QuestionDto['paper_original']>

function solutionFields(question: SolutionContent) {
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
  question: SolutionContent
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
    return <p className="text-sm text-[#627585]">暂未收录原始答案与解析</p>
  }
  return (
    <>
      {groups.map(([group, title]) => {
        const items = content.filter((item) => item.group === group)
        if (!items.length) return null
        return (
          <section key={group} aria-label={title} className="min-w-0 space-y-4">
            {group === 'ai' && (
              <div className="space-y-1">
                <h3 className="text-sm font-semibold text-[#192d3d]">{title}</h3>
                <p className="text-xs text-[#627585]">以下为题库中保留的历史解答，请结合当前题面核对。</p>
              </div>
            )}
            {items.map(({ field, label, provenance }) => {
              const isAnswer = field === 'answer_text'
              return (
                <div
                  key={field}
                  className={isAnswer
                    ? 'min-w-0 rounded-[11px] bg-gradient-to-br from-[#e9f7f3] to-[#f3faf8] px-4 py-3.5 text-[#173f39]'
                    : 'min-w-0 space-y-1.5'}
                >
                  <h4 className={`flex flex-wrap items-center gap-2 font-semibold ${isAnswer ? 'text-sm text-[#00786c]' : 'text-[15px] text-[#192d3d]'}`}>
                    {!isAnswer && <span aria-hidden="true" className="inline-block h-3.5 w-1 rounded-xs bg-[#00786c]" />}
                    {label}
                    {group === 'other' && provenance?.source !== 'human'
                      ? <span className="text-xs font-normal text-[#627585]">来源未标注</span>
                      : <ContentProvenance provenance={provenance} />}
                  </h4>
                  {layout.render(field, '', isAnswer ? 'mt-1.5 font-medium leading-[1.85]' : 'leading-[1.9]')}
                </div>
              )
            })}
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
