'use client'

import Link from 'next/link'
import { useEffect, useState } from 'react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import type {
  PaperDto,
  PaperPatchDto,
  PaperQuestionDto,
  ProcessingHistoryDto,
} from '@/lib/api'
import {
  deleteImportResult,
  getPaper,
  getPaperProcessingHistory,
  getPaperQuestions,
  updatePaper,
} from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'
import { toPaperView } from '@/lib/view-models/papers'
import { PaperMetadataForm } from './PaperMetadataForm'
import { ProcessingHistory } from './ProcessingHistory'


type DetailTab = 'questions' | 'source' | 'history'

export function PaperDetail({ paperId }: { paperId: string }) {
  const [paper, setPaper] = useState<PaperDto | null>(null)
  const [draft, setDraft] = useState<PaperPatchDto | null>(null)
  const [questions, setQuestions] = useState<PaperQuestionDto[]>([])
  const [history, setHistory] = useState<ProcessingHistoryDto[]>([])
  const [tab, setTab] = useState<DetailTab>('questions')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<ProcessingHistoryDto | null>(null)
  const [deletingId, setDeletingId] = useState<string | null>(null)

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
        const [paperResult, questionResult, historyResult] = await Promise.all([
          getPaper(paperId),
          getPaperQuestions(paperId),
          getPaperProcessingHistory(paperId),
        ])
        if (cancelled) return
        setPaper(paperResult)
        setDraft(toPatch(paperResult))
        setQuestions(questionResult.items)
        setHistory(historyResult.items)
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

  if (loading) {
    return <main aria-label="正在加载试卷详情" className="mx-auto max-w-7xl p-8"><div className="h-96 animate-pulse rounded-xl bg-slate-200" /></main>
  }

  if (!paper || !draft) {
    return <main className="mx-auto max-w-7xl p-8"><p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-red-700">{error || '试卷不存在。'}</p></main>
  }

  const view = toPaperView(paper)

  return (
    <main className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header>
        <Link href="/papers" className="text-sm text-slate-500 hover:text-slate-900">← 返回试卷库</Link>
        <h1 className="mt-3 text-3xl font-semibold text-slate-950">{view.title}</h1>
        {view.sourceLabel ? <p className="mt-2 text-sm text-slate-600">{view.sourceLabel}</p> : null}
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

      <PaperMetadataForm value={draft} saving={saving} onChange={setDraft} onSave={() => void save()} />

      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white">
        <div role="tablist" aria-label="试卷详情页签" className="flex border-b border-slate-200 px-3">
          {([
            ['questions', '题目'],
            ['source', '来源信息'],
            ['history', '处理记录'],
          ] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={tab === value}
              onClick={() => setTab(value)}
              className={`border-b-2 px-4 py-3 text-sm font-medium ${tab === value ? 'border-slate-950 text-slate-950' : 'border-transparent text-slate-500'}`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="p-5">
          {tab === 'questions' ? <QuestionRelations items={questions} /> : null}
          {tab === 'source' ? <SourceInformation paper={paper} /> : null}
          {tab === 'history' ? (
            <ProcessingHistory items={history} deletingId={deletingId} onDelete={setDeleteTarget} />
          ) : null}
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
    </main>
  )
}

function QuestionRelations({ items }: { items: PaperQuestionDto[] }) {
  if (items.length === 0) return <p className="py-8 text-center text-sm text-slate-500">暂无题目</p>
  return (
    <ol className="space-y-3">
      {items.map((item) => (
        <li key={item.question_id} className="rounded-lg border border-slate-200 p-4">
          <div className="flex flex-wrap gap-2 text-xs text-slate-500">
            <span>{item.question_type === 'choice' ? '选择题' : '题目'}</span>
            {item.question_no ? <span>原卷题号 {item.question_no}</span> : null}
          </div>
          <p className="mt-2 text-sm text-slate-900">{item.stem_text}</p>
        </li>
      ))}
    </ol>
  )
}

function SourceInformation({ paper }: { paper: PaperDto }) {
  const source = paper.source_info
  if (!source) return <p className="py-8 text-center text-sm text-slate-500">暂无可展示的来源信息</p>
  const rows = [
    ['来源标题', source.source_title],
    ['源文件', source.original_filename],
    ['来源链接', source.source_url],
  ].filter((row): row is [string, string] => Boolean(row[1]))
  if (rows.length === 0) return <p className="py-8 text-center text-sm text-slate-500">暂无可展示的来源信息</p>
  return (
    <dl className="grid grid-cols-[90px_1fr] gap-3 text-sm">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-slate-500">{label}</dt>
          <dd className="break-all text-slate-900">{value}</dd>
        </div>
      ))}
    </dl>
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
    exam_type: paper.exam_type,
  }
}
