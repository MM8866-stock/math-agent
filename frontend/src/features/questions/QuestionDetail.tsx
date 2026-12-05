// 模块职责：前端业务功能模块（frontend/src/features/questions/QuestionDetail.tsx）。
/**
 * 模块职责：题目详情页，展示题干/选项/题图、来源试卷与重复候选，并支持编辑删除。
 */

'use client'

import Link from 'next/link'
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { ContentProvenance } from '@/components/ContentProvenance'
import { QuestionContent, QuestionFigures, QuestionOptions } from '@/components/QuestionContent'
import { DetailSkeleton } from '@/components/Skeleton'
import type { DuplicateCandidateDto, QuestionDto, QuestionPaperDto, QuestionPatchDto } from '@/lib/api'
import {
  API_BASE_URL,
  deleteQuestion,
  getQuestion,
  getQuestionDuplicateCandidates,
  getQuestionPapers,
  updateQuestion,
} from '@/lib/api'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { toErrorView } from '@/lib/view-models/errors'
import { toQuestionView } from '@/lib/view-models/questions'
import { QuestionEditor } from './QuestionEditor'
import { SimilarQuestions } from './SimilarQuestions'
import { QuestionMetadataPanel } from './QuestionMetadataPanel'
import { QuestionProcessingPanel } from './QuestionProcessingPanel'


/** 题目详情入参：题目 ID 与可选的来源试卷 ID（用于返回跳转）。 */
interface QuestionDetailProps {
  questionId: string
  fromPaperId?: string
}

/** 渲染题目详情：按需加载题目、来源试卷与重复候选，并处理编辑与删除流程。 */
export function QuestionDetail({ questionId, fromPaperId }: QuestionDetailProps) {
  const user = useCurrentUser()
  const [question, setQuestion] = useState<QuestionDto | null>(null)
  const [papers, setPapers] = useState<QuestionPaperDto[]>([])
  const [duplicates, setDuplicates] = useState<DuplicateCandidateDto[]>([])
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [deleteOpen, setDeleteOpen] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleted, setDeleted] = useState(false)
  const [stemCopied, setStemCopied] = useState(false)
  const [fullCopied, setFullCopied] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    const initialize = async () => {
      try {
        const [questionResult, paperResult, duplicateResult] = await Promise.all([
          getQuestion(questionId),
          getQuestionPapers(questionId),
          getQuestionDuplicateCandidates(questionId),
        ])
        if (cancelled) return
        setQuestion(questionResult)
        setPapers(paperResult.items)
        setDuplicates(duplicateResult.items)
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
  }, [questionId])

  const refreshQuestion = useCallback(async () => {
    const updated = await getQuestion(questionId)
    setQuestion((current) => current?.id === updated.id ? updated : current)
  }, [questionId])

  const save = async (payload: QuestionPatchDto) => {
    setSaving(true)
    setError(null)
    try {
      setQuestion(await updateQuestion(questionId, payload))
      setEditing(false)
      toast.success('题目修改已保存')
    } catch (saveError) {
      setError(toErrorView(saveError).message)
    } finally {
      setSaving(false)
    }
  }

  const copyStem = async () => {
    if (!question) return
    try {
      if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
      await navigator.clipboard.writeText(question.stem_text)
      setStemCopied(true)
      toast.success('已复制题干')
      window.setTimeout(() => setStemCopied(false), 2000)
    } catch {
      toast.error('复制失败，请手动选中文本复制')
    }
  }

  const copyFullQuestion = async () => {
    if (!question) return
    try {
      if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
      await navigator.clipboard.writeText(formatFullQuestion(question))
      setFullCopied(true)
      toast.success('已复制完整题目（含选项/答案/解析）')
      window.setTimeout(() => setFullCopied(false), 2000)
    } catch {
      toast.error('复制失败，请手动选中文本复制')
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

  const sourcePaper = papers.find((paper) => paper.paper_id === fromPaperId)
  const backHref = fromPaperId ? `/papers/${encodeURIComponent(fromPaperId)}` : '/questions'
  const backLabel = fromPaperId
    ? sourcePaper ? `返回试卷：${sourcePaper.paper_title}` : '返回试卷'
    : '返回题目库'
  const backLink = (
    <Link href={backHref} className="text-sm text-slate-500 hover:text-slate-900">← {backLabel}</Link>
  )

  if (loading) {
    return <DetailSkeleton aria-label="正在加载题目详情" />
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
      <main className="mx-auto max-w-6xl space-y-5 p-8">
        {backLink}
        <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-red-700">{error || '题目不存在。'}</p>
      </main>
    )
  }

  const view = toQuestionView(question)

  return (
    <main className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header>
        {backLink}
        <div className="mt-3 flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-3xl font-semibold text-slate-950">{view.title}</h1>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-sm text-slate-500">
              <span>{view.status.label}</span>
              <span>{view.typeLabel}</span>
              <span>{subjectLabel(question.subject)}</span>
            </div>
          </div>
          <div className="flex gap-2">
            <button type="button" onClick={() => setEditing(true)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium">编辑题目</button>
            {user.role === 'admin' ? (
              <button type="button" onClick={() => setDeleteOpen(true)} className="rounded-lg border border-red-200 px-3 py-2 text-sm font-medium text-red-700">删除题目</button>
            ) : null}
          </div>
        </div>
      </header>

      {error ? <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p> : null}

      {editing ? (
        <QuestionEditor question={question} saving={saving} onCancel={() => setEditing(false)} onSave={(payload) => void save(payload)} />
      ) : (
        <section className="rounded-xl border border-slate-200 bg-white p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
            <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider">题干</span>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                aria-label="复制题干内容"
                onClick={() => void copyStem()}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50/80 px-2 py-1 text-xs font-medium text-slate-600 transition-colors hover:bg-slate-100 hover:text-slate-900"
              >
                <span>{stemCopied ? '已复制' : '复制题干 (Markdown/LaTeX)'}</span>
              </button>
              <button
                type="button"
                aria-label="复制完整题目内容"
                onClick={() => void copyFullQuestion()}
                className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/60 px-2 py-1 text-xs font-medium text-indigo-700 transition-colors hover:bg-indigo-100/70"
              >
                <span>{fullCopied ? '已复制完整题' : '复制完整题'}</span>
              </button>
            </div>
          </div>
          <QuestionContent text={question.stem_text} className="leading-8 text-slate-950" />
          {/* 结构化选项（含纯图选项）带配图引用：选项图挂在对应选项下，不在题干网格重复展示。 */}
          <QuestionOptions
            value={question.options_json}
            figures={question.figures}
            resolveUrl={(figure) => `${API_BASE_URL}/questions/${questionId}/figures/${figure.artifactId}`}
          />
          <QuestionFigures
            value={question.figures}
            role="stem"
            label="题干配图"
            resolveUrl={(figure) => `${API_BASE_URL}/questions/${questionId}/figures/${figure.artifactId}`}
          />
          {question.figures?.some((figure) => !figure.role) ? <p className="mt-4 text-sm text-amber-800">以下配图归属未分类，请对照来源确认。</p> : null}
          <QuestionFigures value={question.figures} role="unclassified" label="未分类配图" resolveUrl={(figure) => `${API_BASE_URL}/questions/${questionId}/figures/${figure.artifactId}`} />
          {question.notes_text?.trim() ? (
            <div className="rounded-lg bg-slate-50 p-4">
              <h2 className="text-sm font-semibold">备注</h2>
              <QuestionContent text={question.notes_text} className="mt-2 text-sm" />
            </div>
          ) : null}
          <button type="button" aria-expanded={expanded} onClick={() => setExpanded((value) => !value)} className="mt-5 rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium">
            {expanded ? '收起答案与解析' : '展开答案与解析'}
          </button>
          {expanded ? (
            <div className="mt-4 grid gap-4 md:grid-cols-2">
              <div className="rounded-lg bg-slate-50 p-4"><h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">答案<ContentProvenance provenance={question.content_provenance?.answer} /></h2><QuestionContent text={question.answer_text || '暂无答案'} className="mt-2 text-sm" /></div>
              <div className="rounded-lg bg-slate-50 p-4"><h2 className="flex flex-wrap items-center gap-2 text-sm font-semibold">解析<ContentProvenance provenance={question.content_provenance?.solution} /></h2><QuestionContent text={question.solution_text || '暂无解析'} className="mt-2 text-sm" /><QuestionFigures value={question.figures} role="solution" label="解析配图" resolveUrl={(figure) => `${API_BASE_URL}/questions/${questionId}/figures/${figure.artifactId}`} /></div>
            </div>
          ) : null}
        </section>
      )}

      {question.id === questionId ? <QuestionProcessingPanel key={`${question.id}:${question.version}`} question={question} /> : null}

      {question.id === questionId ? <QuestionMetadataPanel key={question.id} question={question} onQuestionChanged={refreshQuestion} /> : null}

      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <h2 className="font-semibold text-slate-950">出现过的试卷</h2>
        {papers.length ? (
          <ul className="mt-4 space-y-2">
            {papers.map((paper) => (
              <li key={paper.paper_id}>
                <Link href={`/papers/${paper.paper_id}`} className="flex flex-wrap justify-between gap-2 rounded-lg border border-slate-200 p-3 text-sm hover:bg-slate-50">
                  <span className="font-medium text-slate-900">{paper.paper_title}</span>
                  <span className="text-slate-500">{paper.question_no ? `原卷题号 ${paper.question_no}` : paper.source_citation}</span>
                </Link>
              </li>
            ))}
          </ul>
        ) : <p className="mt-3 text-sm text-slate-500">暂无试卷引用</p>}
      </section>

      {duplicates.length ? (
        <section className="rounded-xl border border-slate-200 bg-white p-5">
          <h2 className="font-semibold text-slate-950">重复候选历史</h2>
          <p className="mt-2 text-sm text-slate-500">共 {duplicates.length} 条候选记录。</p>
        </section>
      ) : null}
      <SimilarQuestions questionId={questionId} />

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
    </main>
  )
}

function removeDescription(paperCount: number) {
  if (paperCount <= 0) return '该题目当前未被任何试卷引用。此操作不可撤销。'
  return `该题目被 ${paperCount} 份试卷引用，删除后会从这些试卷中移除。此操作不可撤销。`
}


function formatFullQuestion(question: QuestionDto): string {
  const parts: string[] = [question.stem_text.trim()]
  const rawOptions = Array.isArray(question.options_json)
    ? question.options_json
    : question.options_json && typeof question.options_json === 'object' && Array.isArray((question.options_json as { options?: unknown }).options)
      ? (question.options_json as { options: unknown[] }).options
      : []
  const optionLines = rawOptions.flatMap((entry) => {
    if (typeof entry === 'string') return entry.trim() ? [entry.trim()] : []
    if (!entry || typeof entry !== 'object') return []
    const record = entry as Record<string, unknown>
    const label = typeof record.label === 'string' ? record.label : typeof record.key === 'string' ? record.key : ''
    const text = typeof record.text === 'string' ? record.text.trim() : ''
    if (!label && !text) return []
    return [label ? `${label}. ${text}` : text]
  })
  if (optionLines.length) parts.push(optionLines.join('\n'))
  if (question.answer_text?.trim()) parts.push(`【答案】\n${question.answer_text.trim()}`)
  if (question.solution_text?.trim()) parts.push(`【解析】\n${question.solution_text.trim()}`)
  return parts.filter(Boolean).join('\n\n')
}

function subjectLabel(subject: string | null) {
  const labels: Record<string, string> = { math: '数学', physics: '物理', chemistry: '化学' }
  return subject ? labels[subject] || subject : '学科未填写'
}
