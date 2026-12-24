// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionDetail.tsx）。
/**
 * 模块职责：题目详情页，展示题面、AI 解答与原卷解析、知识点与三维难度、教材章节及来源试卷，并支持编辑删除与 AI 辅助生成。
 */

'use client'

import { ArrowLeft, ArrowUpRight, BookOpen, Check, PencilLine, Search } from 'lucide-react'
import Link from 'next/link'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { StudentPrintButton } from '@/components/StudentPrintButton'
import printStyles from '../paper-composer/PaperDetail.module.css'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { isOptionLabel } from '@/lib/question-options'
import { FigureImage, QuestionFigures, QuestionOptions, inlineFigurePaths, optionEntries, questionFigures } from '@/components/QuestionContent'
import { EnglishGroupView, EnglishReadingPassageBadge, canUseEnglishGroupLayout } from '@/components/EnglishGroupContent'
import { questionPresentation } from '@/components/QuestionPresentation'
import { resolveEnglishGroup } from '@/lib/english-group'
import { DetailSkeleton } from '@/components/Skeleton'
import type { PaperQuestionDto, ProcessingFeatureCardDto, QuestionFigureDto, QuestionDetailParams, QuestionDto, QuestionPaperDto, QuestionPatchDto } from '@/lib/api'
import {
  API_BASE_URL,
  deleteQuestion,
  getQuestion,
  getQuestionPapers,
  updateQuestion,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { isEnglishSubject, normalizeEnglishReadingPassage, subjectLabel, subjectQuestionTypeLabel, supportsAiSolution, supportsMathTextbook, supportsQuestionMetadata } from '@/lib/subjects'
import { CopyQuestion, MoreQuestionActions } from './QuestionActions'
import { toErrorView } from '@/lib/view-models/errors'
import { toQuestionView } from '@/lib/view-models/questions'
import { QuestionEditor } from './QuestionEditor'
import { SimilarQuestions, useSimilarQuestions } from './SimilarQuestions'
import { QuestionMetadataPanel } from './QuestionMetadataPanel'
import { SolutionViews, type SolutionEntry } from './SolutionViews'
import { TextbookPanel } from './TextbookPanel'


/** 题目详情入参：题目 ID 与可选的来源试卷 ID（用于返回跳转）。 */
interface QuestionDetailProps extends SolutionEntry {
  questionId: string
  paperRow?: PaperQuestionDto
  paperTitle?: string
  paperSubject?: string | null
  onNavigationLockChange?: (editing: boolean) => void
  onQuestionEdited?: () => Promise<void>
  bankQuery?: string
  /** 路由层检测到空值或重复数组等非法来源参数时显式标明，避免降级为宽泛匹配。 */
  invalidPilotSource?: boolean
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

type PilotSourceResolution =
  | { kind: 'default' }
  | { kind: 'scoped'; params: QuestionDetailParams }
  | { kind: 'invalid' }

/** 区分来源缺省、合法限定与非法来源；仅合法 UUID 与正安全整数传给后端，非法来源不降级为宽泛匹配。 */
function resolvePilotSource(
  fromPaperId: string | undefined,
  sourceOrder: string | undefined,
  invalidPilotSource?: boolean,
): PilotSourceResolution {
  if (invalidPilotSource) return { kind: 'invalid' }
  const hasPaper = fromPaperId !== undefined
  const hasOrder = sourceOrder !== undefined
  if (!hasPaper && !hasOrder) return { kind: 'default' }
  if (!hasPaper || !UUID_PATTERN.test(fromPaperId)) return { kind: 'invalid' }
  if (!hasOrder) return { kind: 'scoped', params: { paper_id: fromPaperId } }
  if (!/^[1-9]\d*$/.test(sourceOrder)) return { kind: 'invalid' }
  const order = Number(sourceOrder)
  if (!Number.isSafeInteger(order)) return { kind: 'invalid' }
  return { kind: 'scoped', params: { paper_id: fromPaperId, source_order: order } }
}

function applyPilotSource(question: QuestionDto, source: PilotSourceResolution): QuestionDto {
  if (source.kind === 'invalid' || (question.pilot_solution && question.pilot_solution.version !== question.version)) {
    return { ...question, pilot_solution: null }
  }
  return question
}

function splitFigures(data: QuestionDto) {
  // 与 QuestionOptions 使用相同的标签解析规则。仅显示唯一匹配的绑定，绝不按位置猜图。
  const labels = optionEntries(data.options_json).map(([label]) => label)
  const unbound: QuestionFigureDto[] = []
  const figures = (data.figures ?? []).filter((figure) => {
    if (figure.duplicate_of) return false
    const label = figure.option_label
    if (label == null) return true
    if (figure.role === 'stem' && isOptionLabel(label) && labels.filter((key) => key === label).length === 1) return true
    unbound.push({ ...figure, role: null })
    return false
  })
  const stemFigures = figures.filter((figure) => figure.role === 'stem')
  const unclassified = questionFigures(figures).some((figure) => !figure.role)

  return { figures, stemFigures, unbound, unclassified }
}

/** 切题或切换来源卷/题序时在渲染新内容前卸载旧状态、请求、展开状态和图片，防止跨来源串显。 */
export function QuestionDetail(props: QuestionDetailProps) {
  const scopeKey = JSON.stringify([
    props.questionId,
    props.fromPaperId === undefined ? null : props.fromPaperId,
    props.sourceOrder === undefined ? null : props.sourceOrder,
    Boolean(props.invalidPilotSource),
  ])
  return <QuestionDetailContent key={scopeKey} {...props} />
}

function QuestionDetailContent({
  questionId,
  paperRow,
  paperTitle,
  paperSubject,
  onNavigationLockChange,
  onQuestionEdited,
  bankQuery,
  fromPaperId,
  sourceOrder,
  solutionView,
  solutionSourceId,
  invalidPilotSource,
}: QuestionDetailProps) {
  const entry: SolutionEntry = { fromPaperId, sourceOrder, solutionView, solutionSourceId }
  const embedded = Boolean(paperRow)
  const Root = embedded ? 'div' : 'main'
  const anchorId = useId()
  const [featureCard, setFeatureCard] = useState<ProcessingFeatureCardDto>()
  const [zoom, setZoom] = useState<{ src: string; alt: string }>()
  const dialog = useRef<HTMLDialogElement>(null)
  const user = useCurrentUser()
  const questionRef = useRef<HTMLElement>(null)
  const mountedRef = useRef(true)
  const [metadataActive, setMetadataActive] = useState(false)
  const [deciding, setDeciding] = useState(false)
  const [processingActive, setProcessingActive] = useState(false)
  const [question, setQuestion] = useState<QuestionDto | null>(null)
  const [papers, setPapers] = useState<QuestionPaperDto[]>([])
  const [loading, setLoading] = useState(true)
  // 编辑时固定表单对应的版本，避免异步刷新给旧草稿换上新版本号。
  const [editing, setEditing] = useState<QuestionDto | null>(null)
  const [saving, setSaving] = useState(false)
  const [deleteOpen, setDeleteOpen] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleted, setDeleted] = useState(false)
  const similar = useSimilarQuestions(questionId)
  const [error, setError] = useState<string | null>(null)

  const navigationLocked = Boolean(editing) || deciding
  useEffect(() => {
    onNavigationLockChange?.(navigationLocked)
  }, [navigationLocked, onNavigationLockChange])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    const pilotSource = resolvePilotSource(fromPaperId, sourceOrder, invalidPilotSource)
    const params = pilotSource.kind === 'scoped' ? pilotSource.params : undefined
    const initialize = async () => {
      try {
        const [questionResult, paperResult] = await Promise.all([
          getQuestion(questionId, params),
          embedded ? Promise.resolve({ items: [] }) : getQuestionPapers(questionId),
        ])
        if (cancelled) return
        if (questionResult.id !== questionId) {
          if (!embedded && questionResult.merged_from_id === questionId && UUID_PATTERN.test(questionResult.id)) {
            window.location.replace(`/questions/${questionResult.id}${window.location.search}${window.location.hash}`)
            return
          }
          setError('题目不匹配，请刷新页面。')
          return
        }
        setQuestion(applyPilotSource(questionResult, pilotSource))
        setPapers(paperResult.items)
      } catch (loadError) {
        if (!cancelled) setError(toErrorView(loadError).message)
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    void initialize()
    return () => {
      cancelled = true
    }
  }, [questionId, fromPaperId, sourceOrder, invalidPilotSource, embedded])

  const refreshQuestion = useCallback(async () => {
    const pilotSource = resolvePilotSource(fromPaperId, sourceOrder, invalidPilotSource)
    const params = pilotSource.kind === 'scoped' ? pilotSource.params : undefined
    const updated = applyPilotSource(await getQuestion(questionId, params), pilotSource)
    if (!mountedRef.current) return
    setQuestion((current) => {
      if (current?.id !== updated.id || updated.version < current.version) return current
      // 章节修订与题目版本独立递增，迟到的详情请求不能撤销刚保存的关联。
      return current.textbook && current.textbook.revision > (updated.textbook?.revision ?? 0)
        ? { ...updated, textbook: current.textbook } : updated
    })
  }, [questionId, fromPaperId, sourceOrder, invalidPilotSource, setQuestion])

  const save = async (payload: QuestionPatchDto) => {
    setSaving(true)
    setError(null)
    try {
      const pilotSource = resolvePilotSource(fromPaperId, sourceOrder, invalidPilotSource)
      const updated = applyPilotSource(await updateQuestion(questionId, payload), pilotSource)
      if (!mountedRef.current) return
      setQuestion(updated)
      setEditing(null)
      void onQuestionEdited?.()
      toast.success('题目修改已保存')
    } catch (saveError) {
      if (mountedRef.current) setError(toErrorView(saveError).message)
    } finally {
      if (mountedRef.current) setSaving(false)
    }
  }

  const remove = async () => {
    setDeleting(true)
    setError(null)
    try {
      await deleteQuestion(questionId)
      setDeleted(true)
      setDeleteOpen(false)
    } catch (deleteError) {
      setError(toErrorView(deleteError).message)
      setDeleteOpen(false)
    } finally {
      setDeleting(false)
    }
  }

  const sourcePaper = papers.find((paper) => paper.paper_id === fromPaperId && String(paper.source_order) === entry.sourceOrder)
    ?? papers.find((paper) => paper.paper_id === fromPaperId)
  const backHref = fromPaperId ? `/papers/${encodeURIComponent(fromPaperId)}${sourcePaper ? `?order=${sourcePaper.source_order}` : ''}`
    : bankQuery ? `/questions?${new URLSearchParams(bankQuery)}` : '/questions'
  const backLabel = fromPaperId
    ? sourcePaper ? `返回试卷：${sourcePaper.paper_title}` : '返回试卷'
    : '返回题目库'
  const backLink = (
    <Link href={backHref} title={backLabel} className="inline-flex min-w-0 items-center gap-1.5 text-sm text-slate-600 hover:text-blue-700">
      <ArrowLeft size={16} className="shrink-0" /><span className="truncate">{backLabel}</span>
    </Link>
  )

  if (loading) {
    return embedded
      ? <div role="status" aria-label="正在加载题目详情" className="h-48 animate-pulse rounded-xl bg-slate-100" />
      : <DetailSkeleton aria-label="正在加载题目详情" />
  }
  if (deleted) {
    return (
      <main className="mx-auto max-w-6xl p-8">
        <section className="rounded-xl border border-slate-200 bg-white p-10 text-center">
          <h1 className="text-2xl font-semibold">题目已删除</h1>
          <div className="mt-4">{backLink}</div>
        </section>
      </main>
    )
  }
  if (!question) {
    return (
      <Root className="mx-auto max-w-6xl space-y-5 p-8">
        {!embedded && backLink}
        <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-red-700">{error || '题目不存在。'}</p>
      </Root>
    )
  }

  const view = toQuestionView(question)
  const effectiveSubject = question.subject ?? paperSubject
  const typeLabel = isEnglishSubject(effectiveSubject)
    ? subjectQuestionTypeLabel(effectiveSubject, question.question_type, view.typeLabel, question.english_question_kind)
    : view.typeLabel
  const readingPassage = isEnglishSubject(effectiveSubject)
    ? normalizeEnglishReadingPassage(question.english_question_kind, question.english_reading_passage)
    : null
  const showMetadata = supportsQuestionMetadata(effectiveSubject)
  const showTextbook = supportsMathTextbook(effectiveSubject)
  const showAiSolution = supportsAiSolution(effectiveSubject)
  const { figures, stemFigures, unbound, unclassified } = splitFigures(question)
  const resolveUrl = ({ artifactId }: { artifactId: string }) =>
    `${API_BASE_URL}/questions/${encodeURIComponent(questionId)}/figures/${encodeURIComponent(artifactId)}`
  const layout = questionPresentation({ ...question, figures }, { resolveUrl, legacySourceMath: true })
  const resolvedEnglishGroup = resolveEnglishGroup({
    kind: question.english_question_kind,
    group: question.english_group,
    stemText: question.stem_text,
  })
  const englishGroup = canUseEnglishGroupLayout(resolvedEnglishGroup, question.stem_text, layout.canRenderRange)
    ? resolvedEnglishGroup
    : null
  const inlinePaths = englishGroup ? inlineFigurePaths(question.stem_text) : new Set<string>()
  const stemFigureGrid = (
    <QuestionFigures
      value={layout.remaining.filter((figure) => !inlinePaths.has(figure.path))}
      role="stem"
      label="题干配图"
      resolveUrl={resolveUrl}
    />
  )

  return (
    <Root className={embedded ? 'min-w-0 space-y-4' : 'mx-auto max-w-6xl space-y-4 p-4 sm:space-y-5 sm:px-6 sm:py-5 lg:px-8'}>
      <header className="flex flex-wrap items-center justify-between gap-3">
        {paperRow ? (
          <h2 title={paperTitle} className="text-lg font-semibold text-slate-900">第 {paperRow.question_no || paperRow.source_order} 题</h2>
        ) : <div className="flex min-w-0 items-center gap-2 text-sm sm:gap-3">
          {backLink}
          <span aria-hidden="true" className="text-slate-300">/</span>
          <h1 className="shrink-0 font-semibold text-slate-900">{view.title}</h1>
        </div>}
        {!editing && (
          <div className="flex flex-wrap gap-2">
            <StudentPrintButton contentRef={questionRef} label="打印题面" />
            <button type="button" disabled={deciding} onClick={() => setEditing(question)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">
              <PencilLine size={16} />编辑题目
            </button>
            {!embedded && user.role === 'admin' && <MoreQuestionActions onDelete={() => setDeleteOpen(true)} />}
          </div>
        )}
      </header>

      {error ? <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p> : null}

      {editing && (
        <QuestionEditor question={editing} saving={saving} onCancel={() => setEditing(null)} onSave={(payload) => void save(payload)} />
      )}

      <div
        hidden={Boolean(editing)}
        className={showMetadata ? 'grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(0,1fr)_330px]' : 'grid grid-cols-1 items-start gap-5'}
      >
        <div className="min-w-0 space-y-4">
          <section ref={questionRef} aria-label={embedded ? '题目' : '题目内容'} className="min-w-0 rounded-[15px] border border-[#dee6e9] bg-white px-5 py-5 text-[#192d3d] shadow-[0_2px_4px_rgba(23,58,71,0.02)] sm:px-6 sm:py-6">
            <div className="flex flex-wrap items-center justify-between gap-2.5">
              <div className="flex flex-wrap items-center gap-2.5 text-sm font-medium text-[#627585]">
                <span className="rounded-md bg-[#ecf2fd] px-2.5 py-1 text-xs font-medium text-[#305b9e]">{typeLabel}</span>
                <span>{subjectLabel(effectiveSubject)}</span>
                <span className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs ${view.status.tone === 'success' ? 'bg-[#ecf7f4] text-[#00786c]' : 'bg-[#fff3e3] text-[#965317]'}`}>
                  {view.status.tone === 'success' && <Check size={13} />}{view.status.label}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <CopyQuestion question={question} />
                <button type="button" disabled={similar.loading} onClick={() => void similar.search()}
                  className="inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg border border-[#d9e3e7] bg-white px-3 py-2 text-sm font-medium text-[#192d3d] transition hover:border-[#00786c] hover:text-[#00786c] disabled:opacity-60">
                  <Search size={15} />{similar.loading ? '查找中' : '查找相似题'}
                </button>
              </div>
            </div>

            {!embedded && <div className="mt-3 border-b border-[#dee6e9] pb-3.5">
              <QuestionSources papers={papers} current={sourcePaper} />
            </div>}

            <div className="mt-4 min-w-0 space-y-4 [&_img]:cursor-zoom-in" onLoadCapture={(event) => {
              const image = event.target
              if (image instanceof HTMLImageElement) {
                image.tabIndex = 0
                image.setAttribute('role', 'button')
                image.setAttribute('aria-label', `放大${image.alt}`)
              }
            }} onKeyDown={(event) => {
              if (event.target instanceof HTMLImageElement && ['Enter', ' '].includes(event.key)) {
                event.preventDefault()
                event.target.click()
              }
            }} onClickCapture={(event) => {
              const image = event.target
              if (image instanceof HTMLImageElement) {
                setZoom({ src: image.src, alt: image.alt })
                dialog.current?.showModal()
              }
            }}>
              <div data-student-question-content className={`${printStyles.studentPaper} ${printStyles.paperQuestions} question-math-layout space-y-4 [&_ol[aria-label='题目选项']]:grid [&_ol[aria-label='题目选项']]:grid-cols-1 [&_ol[aria-label='题目选项']]:gap-2.5 [&_ol[aria-label='题目选项']]:space-y-0 [&_ol[aria-label='题目选项']]:bg-transparent [&_ol[aria-label='题目选项']]:p-0 [&_ol[aria-label='题目选项']]:text-[15px] [&_ol[aria-label='题目选项']]:leading-[1.8] [&_ol[aria-label='题目选项']]:sm:grid-cols-2 [&_ol[aria-label='题目选项']>li]:grid-cols-[1.25rem_minmax(0,1fr)] [&_ol[aria-label='题目选项']>li]:rounded-[9px] [&_ol[aria-label='题目选项']>li]:border [&_ol[aria-label='题目选项']>li]:border-[#dee6e9] [&_ol[aria-label='题目选项']>li]:px-3.5 [&_ol[aria-label='题目选项']>li]:py-2.5`}>
                {englishGroup ? (
                  <EnglishGroupView
                    resolved={englishGroup}
                    readingPassage={readingPassage}
                    passageClassName="text-base leading-[1.95] text-[#192d3d] [overflow-wrap:anywhere] sm:text-[17px] [&_.katex]:text-[1.1em]"
                    renderPassage={(className, renderText) => layout.renderRange('stem_text', englishGroup.passageStart, englishGroup.passageEnd, className, renderText)}
                    passageFigures={stemFigureGrid}
                    inlineFigures={{ figures: questionFigures(figures), resolveUrl }}
                  />
                ) : (
                  <>
                    {readingPassage ? (
                      <div className="flex items-center gap-2 text-xs font-semibold text-slate-600 print:text-black">
                        <span>阅读理解</span>
                        <EnglishReadingPassageBadge passage={readingPassage} />
                      </div>
                    ) : null}
                    {layout.render('stem_text', '', 'text-base leading-[1.95] text-[#192d3d] [overflow-wrap:anywhere] sm:text-[17px] [&_.katex]:text-[1.1em]')}
                  </>
                )}
                {/* 结构化选项（含纯图选项）带配图引用：选项图挂在对应选项下，不在题干网格重复展示。 */}
                <QuestionOptions
                  value={question.options_json}
                  figures={stemFigures}
                  resolveUrl={resolveUrl}
                />
                {!englishGroup ? stemFigureGrid : null}
              </div>
              {unbound.length > 0 && (
                <div className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
                  <strong>选项归属待确认</strong>
                  <QuestionFigures value={unbound} role="unclassified" label="待确认选项配图" resolveUrl={resolveUrl}
                    renderFigureInfo={({ optionLabel }) => optionLabel && <small>原标注：选项 {optionLabel}</small>} />
                </div>
              )}
              {unclassified ? <p className="mt-4 text-sm text-[#965317]">以下配图归属未分类，请对照来源确认。</p> : null}
              <QuestionFigures value={figures} role="unclassified" label="未分类配图" resolveUrl={resolveUrl} />
              {question.notes_text?.trim() ? (
                <div className="rounded-lg bg-[#f5f8f9] p-4">
                  <h2 className="text-sm font-semibold text-[#192d3d]">备注</h2>
                  {layout.render('notes_text', '', 'mt-2 text-sm text-[#192d3d]')}
                </div>
              ) : null}
            </div>
            {showMetadata ? (
              <nav aria-label="本题快捷跳转" className="mt-4 flex gap-4 text-sm text-teal-700 lg:hidden">
                <a href={`#${anchorId}-topics`}>知识点与方法 ↓</a>
                <a href={`#${anchorId}-difficulty`}>三维难度 ↓</a>
              </nav>
            ) : null}
          </section>
          <dialog ref={dialog} aria-label="查看大图" className="m-auto max-h-[90dvh] w-[min(92vw,1100px)] rounded-xl p-4 backdrop:bg-slate-900/60" onClose={() => setZoom(undefined)}>
            <button type="button" className="sticky top-0 ml-auto block rounded-lg border bg-white px-3 py-2 text-sm" onClick={() => dialog.current?.close()}>关闭</button>
            {zoom && <FigureImage {...zoom} className="w-full" />}
          </dialog>

          {!editing && <SimilarQuestions {...similar} />}

          <SolutionViews
            allowAiSolution={showAiSolution}
            onDecidingChange={setDeciding}
            onFeatureCard={setFeatureCard}
            question={question}
            entry={entry}
            onQuestionChanged={refreshQuestion}
            metadataActive={metadataActive}
            onActiveChange={setProcessingActive}
          />

          {showTextbook ? (
            <TextbookPanel
              question={question}
              onRefresh={refreshQuestion}
              onSaved={(textbook) => setQuestion((current) => current && textbook.revision >= (current.textbook?.revision ?? 0)
                ? { ...current, textbook } : current)}
            />
          ) : null}
        </div>

        {showMetadata && question.id === questionId && (
          <div className="min-w-0">
            <QuestionMetadataPanel
              featureCard={featureCard}
              anchorId={anchorId}
              question={question}
              onQuestionChanged={refreshQuestion}
              processingActive={processingActive}
              onActiveChange={setMetadataActive}
            />
          </div>
        )}
      </div>

      <ConfirmDialog
        open={deleteOpen}
        title="删除这道题目？"
        description={removeDescription(papers.length)}
        confirmLabel="确认删除题目"
        busyLabel="删除中"
        busy={deleting}
        danger
        onCancel={() => setDeleteOpen(false)}
        onConfirm={remove}
      />
    </Root>
  )
}

function removeDescription(paperCount: number) {
  if (paperCount <= 0) return '该题目当前未被任何试卷引用。此操作不可撤销。'
  return `该题目被 ${paperCount} 份试卷引用，删除后会从这些试卷中移除。此操作不可撤销。`
}

function QuestionSources({ papers, current }: { papers: QuestionPaperDto[]; current?: QuestionPaperDto }) {
  if (!papers.length) return <p className="text-sm text-slate-500">暂无试卷引用</p>
  const primary = current ?? papers[0]
  const other = papers.filter((paper) => paper !== primary)
  const link = (paper: QuestionPaperDto) => (
    <Link key={`${paper.paper_id}:${paper.source_order}`} href={`/papers/${paper.paper_id}?order=${paper.source_order}`}
      className="group flex min-w-0 items-start gap-1.5 text-sm leading-6 text-[#416096] hover:text-blue-800">
      <BookOpen size={16} className="mt-1 shrink-0" />
      <span className="min-w-0 [overflow-wrap:anywhere] group-hover:underline">
        <span>{paper.paper_title}</span>
        {paper.question_no && <span className="font-semibold text-[#294a87]"> · <span>原卷题号 {paper.question_no}</span></span>}
        {!paper.question_no && paper.source_citation && paper.source_citation !== paper.paper_title && ` · ${paper.source_citation}`}
        <ArrowUpRight aria-hidden="true" className="ml-1 inline" size={15} />
      </span>
    </Link>
  )
  return (
    <div aria-label="出现过的试卷" className="space-y-1.5">
      {link(primary)}
      {other.length > 0 && (
        <details className="text-sm">
          <summary className="w-fit cursor-pointer text-slate-500 hover:text-blue-700">其他来源（{other.length}）</summary>
          <div className="mt-2 space-y-1.5">{other.map(link)}</div>
        </details>
      )}
    </div>
  )
}
