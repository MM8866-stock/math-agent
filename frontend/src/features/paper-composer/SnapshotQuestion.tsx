// 模块职责：只渲染已验证的私有题目快照，按明确归属展示配图与答案，不回读原题。

'use client'

import { useState, type ReactElement } from 'react'
import Link from 'next/link'

import { QuestionFigures, QuestionOptions, inlineFigurePaths, questionFigures, type QuestionFigure } from '@/components/QuestionContent'
import { EnglishGroupView, EnglishReadingPassageBadge, canUseEnglishGroupLayout } from '@/components/EnglishGroupContent'
import { questionPresentation } from '@/components/QuestionPresentation'
import { resolveEnglishGroup } from '@/lib/english-group'
import { normalizeEnglishReadingPassage } from '@/lib/subjects'

import { hasSnapshotFormulas, parseQuestionSnapshot, snapshotFigureUrl, type QuestionSnapshot } from './snapshot'
import { isShanghaiComposerSubject, MATH_QUESTION_KIND_LABELS, questionKindLabel } from './subject'
import type { ComposerSubject, SnapshotQuestionProps } from './types'
import { isUuid } from './validation'

export const QUESTION_KIND_LABELS = MATH_QUESTION_KIND_LABELS

export function SnapshotQuestion({ paperId, item, state, subject }: SnapshotQuestionProps): ReactElement {
  const snapshot = parseQuestionSnapshot(item.snapshot)
  const subjectInvalid = snapshot !== null && (
    (isShanghaiComposerSubject(subject) && (snapshot.subject !== subject || snapshot.questionType === 'proof'))
    || (subject === 'math' && snapshot.subject !== null && snapshot.subject !== 'math')
  )
  if (snapshot === null || subjectInvalid || !isUuid(paperId) || !isUuid(item.id) || !isUuid(item.source_question_id)) {
    return (
      <article className="min-w-0 rounded-xl border border-rose-200 bg-rose-50 p-5">
        <p role="alert" className="text-sm text-rose-800">快照格式异常，未展示不完整题目，请重新加载确认。</p>
      </article>
    )
  }
  return (
    <SnapshotContent
      key={`${paperId}:${item.id}:${state}`}
      paperId={paperId}
      item={item}
      state={state}
      subject={subject}
      snapshot={snapshot}
    />
  )
}

function SnapshotContent({
  paperId, item, state, subject, snapshot,
}: SnapshotQuestionProps & { snapshot: QuestionSnapshot }): ReactElement {
  const [answerOpen, setAnswerOpen] = useState(false)
  // 同一题可有多张图加载失败；只有对应图片重试成功才移除该条提示。
  const [failedImages, setFailedImages] = useState<string[]>([])
  const resolveUrl = (figure: QuestionFigure): string => snapshotFigureUrl(paperId, item.id, figure.artifactId, state)
  const layout = questionPresentation({
    stem_text: snapshot.stem,
    answer_text: snapshot.answer,
    analysis_text: snapshot.analysis,
    solution_text: snapshot.solution,
    key_point_text: snapshot.keyPoint,
    notes_text: snapshot.notes,
    figures: snapshot.figures, content_provenance: { presentation: snapshot.presentation },
  }, { resolveUrl })
  const unboundFigures = layout.remaining.filter((figure) => figure.option_label === null)
  const hasUnclassifiedFigures = unboundFigures.some((figure) => figure.role === null)
  const answerRegionId = `snapshot-answer-${item.id}`
  const effectiveSubject: ComposerSubject = subject
    ?? (snapshot.subject === 'english' ? 'english' : snapshot.subject === 'physics' ? 'physics' : 'math')
  const readingPassage = effectiveSubject === 'english'
    ? normalizeEnglishReadingPassage(snapshot.englishQuestionKind, snapshot.englishReadingPassage)
    : null
  const resolvedEnglishGroup = resolveEnglishGroup({
    kind: snapshot.englishQuestionKind,
    group: snapshot.englishGroup,
    stemText: snapshot.stem,
  })
  const englishGroup = canUseEnglishGroupLayout(resolvedEnglishGroup, snapshot.stem, layout.canRenderRange)
    ? resolvedEnglishGroup
    : null
  const inlinePaths = englishGroup ? inlineFigurePaths(snapshot.stem) : new Set<string>()
  const stemFigureGrid = <QuestionFigures value={unboundFigures.filter((figure) => !inlinePaths.has(figure.path))} role="stem" label="题干配图" resolveUrl={resolveUrl} />
  const allowPageBreak = isShanghaiComposerSubject(effectiveSubject) && (snapshot.questionType === 'subjective' || Boolean(englishGroup))

  return (
    <article
      aria-label={`第 ${item.position} 题`}
      data-allow-page-break={allowPageBreak ? 'true' : undefined}
      className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6"
      onErrorCapture={(event) => {
        if (!(event.target instanceof HTMLImageElement)) return
        const url = event.target.src
        setFailedImages((current) => current.includes(url) ? current : [...current, url])
      }}
      onLoadCapture={(event) => {
        if (!(event.target instanceof HTMLImageElement)) return
        const url = event.target.src
        setFailedImages((current) => current.includes(url) ? current.filter((src) => src !== url) : current)
      }}
    >
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-semibold text-slate-900">第 {item.position} 题</h3>
          <span data-paper-print-hide className="rounded-md bg-indigo-50 px-2 py-1 text-xs font-medium text-indigo-700">
            {snapshot.englishKindLabel ?? questionKindLabel(snapshot.questionType, effectiveSubject)}
          </span>
          {readingPassage && !englishGroup ? <EnglishReadingPassageBadge passage={readingPassage} /> : null}
          {snapshot.questionNumber !== null ? <span data-paper-print-hide className="text-xs text-slate-500">原题号 {snapshot.questionNumber}</span> : null}
        </div>
        {item.source_available ? (
          <Link href={`/questions/${encodeURIComponent(item.source_question_id)}`} data-paper-print-hide className="text-sm text-indigo-700 underline underline-offset-4">查看来源</Link>
        ) : <span data-paper-print-hide className="text-xs text-slate-500">历史来源已删除</span>}
      </header>

      {failedImages.length ? <p data-paper-print-hide role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">题图加载失败，请重新加载确认；当前图片不能视为已完整展示。</p> : null}
      <div data-student-question-content className="space-y-4">
        {englishGroup ? (
          <EnglishGroupView
            resolved={englishGroup}
            readingPassage={readingPassage}
            renderPassage={(className, renderText) => layout.renderRange('stem_text', englishGroup.passageStart, englishGroup.passageEnd, className, renderText)}
            passageFigures={stemFigureGrid}
            inlineFigures={{ figures: questionFigures(snapshot.figures), resolveUrl }}
          />
        ) : (
          snapshot.stem?.trim() ? layout.render('stem_text') : <p className="text-sm text-amber-800">题干缺失</p>
        )}
        <QuestionOptions value={snapshot.options} figures={snapshot.figures} resolveUrl={resolveUrl} />
        {!englishGroup ? stemFigureGrid : null}
        {effectiveSubject === 'math' ? <QuestionFigures value={unboundFigures} role="unclassified" label="未分类配图" resolveUrl={resolveUrl} /> : null}
      </div>
      {isShanghaiComposerSubject(effectiveSubject) && hasUnclassifiedFigures ? (
        <div data-paper-print-hide>
          <QuestionFigures value={unboundFigures} role="unclassified" label="未分类配图" resolveUrl={resolveUrl} />
        </div>
      ) : null}

      <div data-paper-print-hide className="border-t border-slate-100 pt-3">
        <button
          type="button"
          aria-expanded={answerOpen}
          aria-controls={answerRegionId}
          onClick={() => setAnswerOpen((open) => !open)}
          className="rounded-lg px-3 py-2 text-sm font-medium text-indigo-700 hover:bg-indigo-50 focus-visible:outline-2 focus-visible:outline-indigo-600"
        >
          答案与解析
        </button>
        {answerOpen ? (
          <div id={answerRegionId} className="mt-3 min-w-0 space-y-4 rounded-lg bg-slate-50 p-4">
            <section aria-label="答案" className="min-w-0">
              <h4 className="mb-2 text-sm font-semibold text-slate-700">答案</h4>
              {snapshot.answer?.trim() ? layout.render('answer_text') : <p className="text-sm text-slate-500">暂无答案</p>}
            </section>
            {snapshot.analysis?.trim() ? (
              <section aria-label="分析" className="min-w-0">
                <h4 className="mb-2 text-sm font-semibold text-slate-700">分析</h4>
                {layout.render('analysis_text')}
              </section>
            ) : null}
            <section aria-label="解析" className="min-w-0">
              <h4 className="mb-2 text-sm font-semibold text-slate-700">解析</h4>
              {snapshot.solution?.trim() ? layout.render('solution_text') : <p className="text-sm text-slate-500">暂无解析</p>}
              <QuestionFigures value={unboundFigures} role="solution" label="解析配图" resolveUrl={resolveUrl} />
            </section>
            {snapshot.keyPoint?.trim() ? (
              <section aria-label="点睛" className="min-w-0">
                <h4 className="mb-2 text-sm font-semibold text-slate-700">点睛</h4>
                {layout.render('key_point_text')}
              </section>
            ) : null}
            {snapshot.notes?.trim() ? (
              <section aria-label="备注" className="min-w-0">
                <h4 className="mb-2 text-sm font-semibold text-slate-700">备注</h4>
                {layout.render('notes_text')}
              </section>
            ) : null}
            {hasSnapshotFormulas(snapshot.formulas) ? (
              <details className="min-w-0 text-sm text-slate-600">
                <summary className="cursor-pointer">公式原始数据</summary>
                <pre className="mt-2 max-w-full overflow-x-auto rounded-md bg-white p-3 text-xs">{JSON.stringify(snapshot.formulas, null, 2)}</pre>
              </details>
            ) : null}
          </div>
        ) : null}
      </div>
    </article>
  )
}
