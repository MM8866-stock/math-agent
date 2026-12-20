// 模块职责：题库内轻量英语手选组卷面板，复用冻结预览、快照题面、保存、学生版打印与保存卷详情入口。

'use client'

import Link from 'next/link'
import { useRef, type ReactElement } from 'react'

import { StudentPrintButton } from '@/components/StudentPrintButton'

import { CountTable, paperDate, totalActual, totalShortfall } from './CountTable'
import styles from './PaperDetail.module.css'
import { SnapshotQuestion } from './SnapshotQuestion'
import { composerSubjectShortLabel, composerSubjectTitle, conditionsSubject, isShanghaiComposerSubject, paperScopeBadge, questionKindLabel } from './subject'
import { ENGLISH_QUESTION_KINDS } from './types'
import type { EnglishManualComposerController } from './useEnglishManualComposer'

const secondaryButton = 'rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:opacity-40'
const primaryButton = 'rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 disabled:cursor-not-allowed disabled:bg-slate-300'

export function EnglishManualComposerPanel({
  composer,
}: {
  composer: EnglishManualComposerController
}): ReactElement | null {
  const questionsRef = useRef<HTMLElement>(null)
  if (!composer.open) return null

  const { state, selection, grade, conditionsChanged, busy, draftLocked, subject } = composer
  const paper = state.preview
  const paperSubject = paper !== null && isShanghaiComposerSubject(conditionsSubject(paper.conditions))
    ? conditionsSubject(paper.conditions)
    : subject
  const shortLabel = composerSubjectShortLabel(subject)
  const fullTitle = composerSubjectTitle(subject)
  const previewPrintTitle = composer.title.trim() || `${composerSubjectTitle(paperSubject)}手选练习卷（预览）`
  const liveSummary = ENGLISH_QUESTION_KINDS
    .filter((kind) => selection.counts[kind] > 0)
    .map((kind) => `${questionKindLabel(kind, subject)} ${selection.counts[kind]}`)
    .join(' · ')

  return (
    <section
      aria-label={`${shortLabel}手选组卷面板`}
      className={`min-w-0 space-y-5 rounded-xl border border-indigo-200 bg-white p-4 shadow-sm sm:p-6 ${paper !== null ? styles.studentPaper : ''}`}
    >
      <div data-paper-print-hide className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-semibold text-slate-900">{fullTitle}手选组卷</h2>
            {grade !== null ? (
              <span className="rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-medium text-sky-800">
                {grade} · 已选 {selection.eligible.length} 题
              </span>
            ) : null}
          </div>
          {liveSummary ? (
            <p className="text-xs text-slate-500">按勾选顺序锁定题序：{liveSummary}</p>
          ) : (
            <p className="text-xs text-slate-500">按当前勾选顺序精确成卷，不自动补题或随机替换。</p>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap gap-2">
          <button
            type="button"
            disabled={!composer.canRegenerate}
            onClick={composer.regenerate}
            className={secondaryButton}
          >
            {state.generation !== null ? '正在生成…' : '重新生成预览'}
          </button>
          <button
            type="button"
            disabled={!composer.canClose}
            onClick={composer.close}
            className={secondaryButton}
          >
            收起面板
          </button>
        </div>
      </div>

      {composer.notice !== null ? (
        <p data-paper-print-hide role="status" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {composer.notice}
        </p>
      ) : null}
      {state.error !== null ? (
        <p data-paper-print-hide role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
          {state.error}
        </p>
      ) : null}
      {composer.retryGenerationInput !== null ? (
        <div data-paper-print-hide className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
          <p className="text-sm text-slate-600">重试将使用原请求标识与原手选题目清单，不会重复创建或随机替换。</p>
          <button
            type="button"
            onClick={composer.retryGeneration}
            disabled={busy || draftLocked}
            className={secondaryButton}
          >
            重试生成
          </button>
        </div>
      ) : null}

      {state.generation !== null && paper === null ? (
        <p data-paper-print-hide role="status" className="py-4 text-sm text-slate-500">正在按所选题目顺序生成冻结预览…</p>
      ) : null}

      {paper !== null ? (
        <>
          <div className={`min-w-0 space-y-4 rounded-xl border border-slate-200 bg-slate-50/40 p-4 sm:p-5 ${styles.paperHeader}`}>
            <div data-paper-print-hide className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <h3 className="text-base font-semibold text-slate-900">
                  {paper.state === 'saved' ? '已保存手选试卷' : '手选组卷预览'}
                </h3>
              </div>
              <StudentPrintButton key={paper.id} contentRef={questionsRef} label="打印试卷" />
            </div>

            {paper.state === 'preview' ? (
              <div className={styles.printOnlyTitle}>
                <p className={styles.printHeading}>{previewPrintTitle}</p>
              </div>
            ) : null}

            {conditionsChanged ? (
              <div data-paper-print-hide className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                <strong>条件已更改</strong>
                <p className="mt-1">当前勾选题目或年级已变化；下方仍为原条件的冻结预览，请重新生成预览后再保存。</p>
              </div>
            ) : null}

            {paper.state !== 'saved' ? (
              <p className={`text-sm text-slate-600 ${styles.paperMeta}`}>{paperScopeBadge(paper.conditions)}</p>
            ) : null}

            <div data-paper-print-hide>
              <CountTable counts={paper.counts} subject={paperSubject} />
            </div>
            <p data-paper-print-hide className="text-sm text-slate-600">
              实际 {totalActual(paper.counts)} 题 · 缺口 {totalShortfall(paper.counts)} 题
            </p>

            {paper.state === 'preview' ? (
              <div data-paper-print-hide className="space-y-3 border-t border-slate-200/80 pt-4">
                <p className="text-xs text-slate-500">预览有效期至 {paperDate(paper.expires_at)}，保存后不再受预览期限限制。</p>
                <label className="block text-sm font-medium text-slate-700">
                  试卷标题
                  <input
                    type="text"
                    maxLength={120}
                    value={composer.title}
                    disabled={draftLocked || busy}
                    onChange={(event) => composer.editTitle(event.target.value)}
                    className="mt-2 w-full min-w-0 rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-slate-900 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-100"
                    placeholder="请输入保存后的试卷标题"
                  />
                </label>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={composer.save}
                    disabled={!composer.canSave || draftLocked}
                    className={primaryButton}
                  >
                    {state.save !== null ? '正在保存…' : '保存试卷'}
                  </button>
                  {composer.retrySaveInput !== null ? (
                    <button
                      type="button"
                      onClick={composer.retrySave}
                      disabled={busy}
                      className={secondaryButton}
                    >
                      重试保存
                    </button>
                  ) : null}
                </div>
                {composer.retrySaveInput !== null ? (
                  <p className="text-xs text-slate-500">将使用原标题、原预览签名和同一试卷重试；确认前不修改条件或标题。</p>
                ) : null}
              </div>
            ) : (
              <div className={`space-y-2 border-t border-slate-200/80 pt-4 ${styles.savedPaperSummary}`}>
                <p className={`break-words font-semibold text-slate-900 ${styles.printHeading}`}>{paper.title}</p>
                <p className={`text-sm text-slate-600 ${styles.paperMeta}`}>{paperScopeBadge(paper.conditions)}</p>
                <p data-paper-print-hide className="text-xs text-slate-500">保存于 {paperDate(paper.saved_at)} · 仅创建者可见</p>
                <Link
                  data-paper-print-hide
                  href={`/paper-composer/${encodeURIComponent(paper.id)}`}
                  className="inline-block text-sm font-medium text-indigo-700 underline underline-offset-4"
                >
                  打开保存卷详情
                </Link>
              </div>
            )}
          </div>

          <section ref={questionsRef} aria-label="手选组卷题目" className={`min-w-0 space-y-4 ${styles.paperQuestions}`}>
            {paper.items.map((item) => (
              <SnapshotQuestion
                key={`${paper.id}:${item.id}:${paper.state}`}
                paperId={paper.id}
                item={item}
                state={paper.state}
                subject={paperSubject}
              />
            ))}
          </section>
        </>
      ) : null}
    </section>
  )
}
