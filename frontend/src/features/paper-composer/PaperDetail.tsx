// 模块职责：加载本人已保存试卷的独立快照，隔离旧 ID、失败响应及失效请求。

'use client'

import { StudentPrintButton } from '@/components/StudentPrintButton'
import Link from 'next/link'
import { useEffect, useRef, useState, type ReactElement } from 'react'

import { getPaper } from '@/lib/api/paper-composer'

import { CountTable, paperDate, totalActual, totalShortfall } from './CountTable'
import { difficultyConditionText } from './difficulty'
import { composerErrorMessage, ComposerProtocolError } from './errors'
import { SnapshotQuestion } from './SnapshotQuestion'
import { hasCompleteSnapshots } from './snapshot'
import { conditionsSubject, isShanghaiComposerSubject, paperScopeBadge } from './subject'
import type { PaperView } from './types'
import { isPaperView, isUuid } from './validation'
import styles from './PaperDetail.module.css'

type DetailResult =
  | { paperId: string; attempt: number; paper: PaperView; error: null }
  | { paperId: string; attempt: number; paper: null; error: string }

export function PaperDetail({ paperId }: { paperId: string }): ReactElement {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<DetailResult | null>(null)
  const questionsRef = useRef<HTMLElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    async function load() {
      try {
        if (!isUuid(paperId)) throw new ComposerProtocolError('试卷不存在或无权访问。')
        const response: unknown = await getPaper(paperId, controller.signal)
        if (!active || controller.signal.aborted) return
        if (!isPaperView(response) || response.state !== 'saved' || response.id.toLowerCase() !== paperId.toLowerCase()
          || !hasCompleteSnapshots(response)) {
          throw new ComposerProtocolError('快照格式异常，未展示不完整试卷。')
        }
        setResult({ paperId, attempt, paper: response, error: null })
      } catch (error: unknown) {
        if (!active || controller.signal.aborted) return
        setResult({ paperId, attempt, paper: null, error: composerErrorMessage(error, '详情加载失败，请稍后重试。') })
      }
    }
    void load()
    return () => { active = false; controller.abort() }
  }, [paperId, attempt])

  const current = result?.paperId === paperId && result.attempt === attempt ? result : null
  const paper = current?.paper ?? null
  const paperSubject = paper !== null ? conditionsSubject(paper.conditions) : 'math'
  const backHref = isShanghaiComposerSubject(paperSubject)
    ? `/paper-composer?subject=${paperSubject}`
    : '/paper-composer'

  return (
    <main className={`mx-auto min-w-0 max-w-5xl space-y-6 p-4 sm:p-6 lg:p-8 ${paper ? styles.studentPaper : ''}`}>
      <Link href={backHref} data-paper-print-hide className="inline-block text-sm font-medium text-indigo-700 underline underline-offset-4">返回智能组卷</Link>
      {paper === null ? (
        <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-6">
          <h1 className="text-xl font-bold text-slate-900">保存卷详情</h1>
          {current?.error ? (
            <>
              <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{current.error}</p>
              <button type="button" onClick={() => setAttempt((value) => value + 1)} className="rounded-lg border border-slate-300 px-4 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-indigo-600">重试加载</button>
            </>
          ) : <p role="status" className="text-sm text-slate-500">正在加载试卷…</p>}
        </section>
      ) : (
        <>
          <header className={`min-w-0 space-y-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6 ${styles.paperHeader}`}>
            <div data-paper-print-hide className="flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-full bg-emerald-50 px-2.5 py-1 font-semibold text-emerald-800">已保存</span>
              {paperSubject === 'math' ? <span className="rounded-full bg-slate-100 px-2.5 py-1 font-semibold text-slate-700">{paperScopeBadge(paper.conditions)}</span> : null}
              {Array.isArray(paper.conditions.question_ids) ? <span className="rounded-full bg-indigo-50 px-2.5 py-1 font-semibold text-indigo-700">手选题</span> : null}
              <span className="text-slate-500">仅创建者可见 · 独立持久快照</span>
            </div>
            <div className={`flex flex-wrap items-start justify-between gap-3 ${styles.paperTitle}`}>
              <div className="min-w-0">
                <h1 className="min-w-0 break-words text-2xl font-bold tracking-tight text-slate-900">{paper.title}</h1>
                {isShanghaiComposerSubject(paperSubject) ? <p className={`mt-1 text-sm text-slate-600 ${styles.paperMeta}`}>{paperScopeBadge(paper.conditions)}</p> : null}
              </div>
              <StudentPrintButton contentRef={questionsRef} label="打印试卷" />
            </div>
            <div data-paper-print-hide className="space-y-3">
              {paperSubject === 'math' ? <p className="text-sm text-slate-600">难度条件：{difficultyConditionText(paper.conditions.difficulty)}</p> : null}
              <p className="text-sm text-slate-600">实际 {totalActual(paper.counts)} 题 · 缺口 {totalShortfall(paper.counts)} 题</p>
              <p className="text-xs text-slate-500">保存于 {paperDate(paper.saved_at)}</p>
              {paper.result_status === 'partial' ? <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">题量不足：已按原条件的实际匹配数量保存，未放宽范围。</p> : null}
              <CountTable counts={paper.counts} subject={paperSubject} />
            </div>
          </header>
          <section ref={questionsRef} aria-label="已保存题目快照" className={`min-w-0 space-y-4 ${styles.paperQuestions}`}>
            {paper.items.map((item) => <SnapshotQuestion key={`${paper.id}:${item.id}:saved`} paperId={paper.id} item={item} state="saved" subject={paperSubject} />)}
          </section>
        </>
      )}
    </main>
  )
}
