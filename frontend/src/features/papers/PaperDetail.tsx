// 模块职责：前端业务功能模块（frontend/src/features/papers/PaperDetail.tsx）。
/**
 * 模块职责：试卷详情页，展示题目、来源、处理历史与审计事件，并支持元数据编辑。
 */

'use client'

import Link from 'next/link'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { EnglishGroupPreview, EnglishReadingPassageBadge } from '@/components/EnglishGroupContent'
import { QuestionContent } from '@/components/QuestionContent'
import { DetailSkeleton } from '@/components/Skeleton'
import { solutionViews } from '@/features/questions/SolutionViews'
import type {
  AuditEventDto,
  PaperDto,
  PaperPatchDto,
  PaperQuestionDto,
  ProcessingHistoryDto,
} from '@/lib/api'
import {
  API_BASE_URL,
  deletePaperHistoricalResults,
  deleteImportResult,
  getPaper,
  getPaperAuditEvents,
  getPaperProcessingHistory,
  getPaperQuestions,
  updatePaper,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { useAuth } from '@/lib/auth/AuthProvider'
import { isEnglishSubject, normalizeEnglishReadingPassage, subjectLabel, subjectQuestionTypeLabel, supportsAiSolution } from '@/lib/subjects'
import { resolveEnglishGroup } from '@/lib/english-group'
import { toErrorView } from '@/lib/view-models/errors'
import { toPaperView } from '@/lib/view-models/papers'
import { questionPreview } from '@/lib/view-models/question-preview'
import { questionTypeLabel } from '@/lib/view-models/questions'
import { PaperMetadataForm } from './PaperMetadataForm'
import { PaperReader } from './PaperReader'
import { ProcessingHistory } from './ProcessingHistory'
import { PaperPilotList } from './PaperPilot'


/** 详情页标签页：题目、来源、处理历史与审计事件。 */
type DetailTab = 'reader' | 'questions' | 'source' | 'history' | 'audit'

/** 渲染试卷详情：元数据表单、各标签页内容与删除/重跑等操作。 */
export function PaperDetail({ paperId, initialTab = 'questions' }: { paperId: string; initialTab?: 'reader' | 'questions' }) {
  const currentUser = useCurrentUser()
  const [paper, setPaper] = useState<PaperDto | null>(null)
  const [draft, setDraft] = useState<PaperPatchDto | null>(null)
  const [questions, setQuestions] = useState<PaperQuestionDto[]>([])
  const [history, setHistory] = useState<ProcessingHistoryDto[]>([])
  const [auditEvents, setAuditEvents] = useState<AuditEventDto[]>([])
  const [auditError, setAuditError] = useState<string | null>(null)
  const [tab, setTab] = useState<DetailTab>(initialTab)
  const [editing, setEditing] = useState(initialTab === 'questions')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<ProcessingHistoryDto | null>(null)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [cleanupOpen, setCleanupOpen] = useState(false)
  const [cleaning, setCleaning] = useState(false)

  const applyPaper = (nextPaper: PaperDto) => {
    setPaper(nextPaper)
    setDraft(toPatch(nextPaper))
  }

  const refreshPaper = async () => {
    setError(null)
    setConflict(false)
    try {
      applyPaper(await getPaper(paperId))
    } catch (refreshError) {
      setError(toErrorView(refreshError).message)
    }
  }

  useEffect(() => {
    let cancelled = false
    const initialize = async () => {
      try {
        const [paperResult, questionResult, historyResult, auditResult] = await Promise.all([
          getPaper(paperId),
          getPaperQuestions(paperId),
          getPaperProcessingHistory(paperId),
          getPaperAuditEvents(paperId)
            .then((result) => ({ result, error: null }))
            .catch((auditLoadError) => ({ result: { items: [] }, error: toErrorView(auditLoadError).message })),
        ])
        if (cancelled) return
        setPaper(paperResult)
        setDraft(toPatch(paperResult))
        setQuestions(questionResult.items)
        setHistory(historyResult.items)
        setAuditEvents(auditResult.result.items)
        setAuditError(auditResult.error)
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
  }, [paperId])

  const save = async () => {
    if (!draft) return
    setSaving(true)
    setError(null)
    setConflict(false)
    try {
      applyPaper(await updatePaper(paperId, draft))
      toast.success('试卷信息已保存')
    } catch (saveError) {
      const view = toErrorView(saveError)
      setError(view.message)
      setConflict(view.conflict)
    } finally {
      setSaving(false)
    }
  }

  const removeHistory = async () => {
    if (!deleteTarget) return
    setDeletingId(deleteTarget.id)
    setError(null)
    try {
      await deleteImportResult(deleteTarget.id)
      setHistory((current) => current.filter((item) => item.id !== deleteTarget.id))
      setDeleteTarget(null)
    } catch (deleteError) {
      setError(toErrorView(deleteError).message)
    } finally {
      setDeletingId(null)
    }
  }

  const cleanupHistory = async () => {
    setCleaning(true)
    setError(null)
    try {
      await deletePaperHistoricalResults(paperId)
      const historyResult = await getPaperProcessingHistory(paperId)
      setHistory(historyResult.items)
      try {
        const auditResult = await getPaperAuditEvents(paperId)
        setAuditEvents(auditResult.items)
        setAuditError(null)
      } catch (auditRefreshError) {
        setAuditError(toErrorView(auditRefreshError).message)
      }
      setCleanupOpen(false)
    } catch (cleanupError) {
      setError(toErrorView(cleanupError).message)
    } finally {
      setCleaning(false)
    }
  }

  if (loading) {
    return <DetailSkeleton aria-label="正在加载试卷详情" />
  }

  if (!paper || !draft) {
    return (
      <main className="mx-auto max-w-7xl space-y-4 p-8">
        <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-red-700">{error || '试卷不存在。'}</p>
        <Link href="/papers" className="inline-flex rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">
          ← 返回试卷库
        </Link>
      </main>
    )
  }

  const view = toPaperView(paper)

  return (
    <main className="mx-auto w-full min-w-0 max-w-[1300px] space-y-3 px-3 py-4 sm:px-5 lg:px-7">
      <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-64">
        <Link href="/papers" className="text-sm text-slate-500 hover:text-slate-900">← 返回试卷库</Link>
        <h1 className="mt-1 text-base font-semibold text-slate-900 [overflow-wrap:anywhere] sm:text-xl">{view.title}</h1>
        {paper.subject || view.sourceLabel ? (
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-600">
            {paper.subject ? (
              <span className="rounded bg-blue-50 px-2 py-0.5 font-medium text-blue-700">
                {subjectLabel(paper.subject)}
              </span>
            ) : null}
            {view.sourceLabel ? <p>{view.sourceLabel}</p> : null}
          </div>
        ) : null}
        </div>
        <button type="button" aria-expanded={editing} onClick={() => setEditing(!editing)}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 hover:bg-slate-50">
          {editing ? '收起试卷信息' : '编辑试卷信息'}
        </button>
        {paper.source_info?.standard_file_id ? (
          <a href={`${API_BASE_URL}/papers/${paper.id}/standard-pdf`} target="_blank" rel="noreferrer" className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">
            打开标准 PDF
          </a>
        ) : null}
      </header>

      {error ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">
          <span>{error}</span>
          {conflict ? (
            <button type="button" onClick={() => void refreshPaper()} className="rounded-md border border-red-200 bg-white px-3 py-1.5 font-medium">
              刷新最新数据
            </button>
          ) : null}
        </div>
      ) : null}

      {editing && <PaperMetadataForm value={draft} saving={saving} onChange={setDraft} onSave={() => void save()} />}

      <section className="min-w-0">
        <div role="tablist" aria-label="试卷详情页签" className="flex overflow-x-auto border-b border-slate-200">
          {([
            ['reader', '逐题阅读'],
            ['questions', '整卷浏览'],
            ['source', '来源信息'],
            ['history', '处理记录'],
            ['audit', '审计记录'],
          ] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={tab === value}
              onClick={() => setTab(value)}
              className={`shrink-0 whitespace-nowrap border-b-2 px-2 py-2.5 text-xs font-medium sm:px-4 sm:text-sm ${tab === value ? 'border-teal-700 text-teal-800' : 'border-transparent text-slate-600'}`}
            >
              {label}
            </button>
          ))}
        </div>
        <div role="tabpanel" className={tab === 'reader' ? 'min-w-0' : 'mt-4 rounded-xl border border-slate-200 bg-white p-4'}>
          {tab === 'reader' ? (
            <PaperReader items={questions} paperId={paper.id} paperTitle={view.title} paperSubject={paper.subject} onRefresh={async () => {
              const result = await getPaperQuestions(paper.id)
              setQuestions(result.items)
            }} />
          ) : null}
          {tab === 'questions' ? <QuestionRelations key={paper.id} items={questions} paperId={paper.id} subject={paper.subject} /> : null}
          {tab === 'source' ? <SourceInformation paper={paper} /> : null}
          {tab === 'history' ? (
            <div className="space-y-4">
              {currentUser.role === 'admin' && history.some((item) => !item.is_current_result) ? (
                <div className="flex justify-end">
                  <button type="button" disabled={deletingId !== null || cleaning} onClick={() => setCleanupOpen(true)} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50">
                    清理全部历史结果
                  </button>
                </div>
              ) : null}
              <ProcessingHistory items={history} deletingId={deletingId} canDelete={currentUser.role === 'admin'} onDelete={setDeleteTarget} />
            </div>
          ) : null}
          {tab === 'audit' ? <AuditEvents items={auditEvents} error={auditError} /> : null}
        </div>
      </section>

      <ConfirmDialog
        open={deleteTarget !== null}
        title="删除历史处理结果？"
        description="将删除本次历史处理产物；当前结果和仍被试卷引用的正式题不会被删除。"
        confirmLabel="确认删除结果"
        busyLabel="删除中"
        busy={deletingId !== null}
        danger
        onCancel={() => setDeleteTarget(null)}
        onConfirm={removeHistory}
      />
      <ConfirmDialog
        open={cleanupOpen}
        title="清理全部历史处理结果？"
        description="当前结果会保留；历史任务产物删除后不可恢复。"
        confirmLabel="确认清理"
        busyLabel="清理中"
        busy={cleaning}
        danger
        onCancel={() => setCleanupOpen(false)}
        onConfirm={cleanupHistory}
      />
    </main>
  )
}

function questionLink(paperId: string, item: PaperQuestionDto, solutionView?: string) {
  return {
    pathname: `/questions/${item.question_id}`,
    query: {
      fromPaper: paperId,
      sourceOrder: item.source_order,
      ...(item.solution_source_id ? { solutionSourceId: item.solution_source_id } : {}),
      ...(solutionView ? { solutionView } : {}),
    },
  }
}

function QuestionRelations({ items, paperId, subject }: { items: PaperQuestionDto[]; paperId: string; subject: string | null }) {
  if (items.length === 0) return <p className="py-8 text-center text-sm text-slate-500">暂无题目</p>
  const allowAi = supportsAiSolution(subject)
  const displayItems = allowAi ? items : items.map((item) => (item.pilot_solution ? { ...item, pilot_solution: null } : item))
  const visibleViews = allowAi ? solutionViews : solutionViews.filter((item) => item.value === 'original')
  return (
    <PaperPilotList items={displayItems}>
      {(item) => {
        const readingPassage = isEnglishSubject(subject)
          ? normalizeEnglishReadingPassage(item.english_question_kind, item.english_reading_passage)
          : null
        const englishGroup = !item.pilot_solution
          ? resolveEnglishGroup({
              kind: item.english_question_kind,
              group: item.english_group,
              stemText: item.stem_text,
            })
          : null
        const typeLabel = subjectQuestionTypeLabel(
          subject,
          item.question_type,
          questionTypeLabel(item.question_type),
          item.english_question_kind,
        )
        return (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <span className="rounded bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">{typeLabel}</span>
              {readingPassage ? <EnglishReadingPassageBadge passage={readingPassage} compact /> : null}
              {item.question_no ? <span>原卷题号 {item.question_no}</span> : null}
            </div>
            <Link href={questionLink(paperId, item)} className="mt-2 block text-sm leading-7 text-slate-900 hover:underline">
              {item.pilot_solution ? (
                <QuestionContent text={item.stem_text} legacySourceArcs legacySourceSqrtFraction className="text-base leading-8 print:max-h-28 print:overflow-hidden" />
              ) : englishGroup ? (
                <EnglishGroupPreview kind={englishGroup.kind} group={englishGroup.group} />
              ) : (
                <QuestionContent text={questionPreview(item.stem_text)} legacySourceArcs legacySourceSqrtFraction className="max-h-28 overflow-hidden" />
              )}
            </Link>
            {item.has_zjw_annotated_source ? (
              <div className="mt-3 flex flex-wrap gap-2">
                {visibleViews.map(({ value, label }) => (
                  <Link
                    key={value}
                    href={questionLink(paperId, item, value)}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
                  >
                    {label}
                  </Link>
                ))}
              </div>
            ) : null}
          </>
        )
      }}
    </PaperPilotList>
  )
}

function SourceInformation({ paper }: { paper: PaperDto }) {
  const { checkResourceSession } = useAuth()
  const [pdfKey, setPdfKey] = useState(0)
  const source = paper.source_info
  if (!source) return <p className="py-8 text-center text-sm text-slate-500">暂无可展示的来源信息</p>
  const rows = [
    ['来源标题', source.source_title],
    ['源文件', source.original_filename],
    ['来源链接', source.source_url],
  ].filter((row): row is [string, string] => Boolean(row[1]))
  if (rows.length === 0 && !source.standard_file_id) return <p className="py-8 text-center text-sm text-slate-500">暂无可展示的来源信息</p>
  return (
    <div className="space-y-5">
    <dl className="grid grid-cols-[90px_1fr] gap-3 text-sm">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-slate-500">{label}</dt>
          <dd className="break-all text-slate-900">{value}</dd>
        </div>
      ))}
    </dl>
    {source.standard_file_id ? (
      <div>
        <iframe key={pdfKey} title="标准试卷 PDF" src={`${API_BASE_URL}/papers/${paper.id}/standard-pdf`} onLoad={checkResourceSession} onError={checkResourceSession} className="h-[36rem] w-full rounded-lg border border-slate-200 bg-slate-50" />
        <p className="mt-2 text-sm text-slate-600">PDF 无法显示？ <button type="button" className="underline" onClick={() => { checkResourceSession(); setPdfKey((value) => value + 1) }}>检查登录状态并重试</button></p>
      </div>
    ) : null}
    </div>
  )
}

function AuditEvents({ items, error }: { items: AuditEventDto[]; error: string | null }) {
  if (!items.length) return <p className={`py-8 text-center text-sm ${error ? 'text-red-700' : 'text-slate-500'}`}>{error || '暂无审计记录'}</p>
  return (
    <div className="space-y-3">
    {error ? <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p> : null}
    <ol className="space-y-3">
      {items.map((item) => (
        <li key={item.id} className="rounded-lg border border-slate-200 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-medium text-slate-900">{item.action}</p>
            <time className="text-xs text-slate-500" dateTime={item.created_at}>{new Date(item.created_at).toLocaleString('zh-CN')}</time>
          </div>
          <p className="mt-2 text-xs text-slate-500">操作者：{item.actor_role || 'system'}</p>
          {item.reason ? <p className="mt-2 text-sm text-slate-700">{item.reason}</p> : null}
        </li>
      ))}
    </ol>
    </div>
  )
}

function toPatch(paper: PaperDto): PaperPatchDto {
  return {
    version: paper.version,
    paper_title: paper.paper_title,
    subject: paper.subject,
    stage: paper.stage,
    grade: paper.grade,
    semester: paper.semester,
    exam_year: paper.exam_year,
    region: paper.region,
    school: paper.school ?? null,
    exam_type: paper.exam_type,
  }
}
