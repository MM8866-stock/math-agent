// 模块职责：仅呈现参考批内单题与显式图归属；答案解析默认折叠，不展示原题来源。

'use client'

import { useId, useState } from 'react'
import { QuestionContent, QuestionFigures, QuestionOptions, type QuestionFigure } from '@/components/QuestionContent'
import { referenceFigureUrl } from '@/lib/api/difficulty-reference'
import type { BlindEntryView, QuestionType } from './types'
import { CARD_STYLE, COURSE_LABELS, SECONDARY_BUTTON } from './view-models'

const QUESTION_TYPE_LABELS: Record<QuestionType, string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
}

export function BlindQuestion({ setId, entry }: { setId: string; entry: BlindEntryView }) {
  const [expanded, setExpanded] = useState(false)
  const solutionId = useId()
  const question = entry.question
  const resolveUrl = (figure: QuestionFigure) => referenceFigureUrl(setId, entry.id, figure.artifactId)
  const explicitLabelCount = (label: string) => question.options.filter((option) => option.label === label).length
  const optionFigures = question.figures.filter((figure) => figure.role === 'stem' && figure.option_label !== null && explicitLabelCount(figure.option_label) === 1)
  const stemFigures = question.figures.filter((figure) => figure.role === 'stem' && figure.option_label === null)
  const solutionFigures = question.figures.filter((figure) => figure.role === 'solution')
  // 未知归属或无法唯一绑定的标签只单列；不以选项位置推断身份，不重复挂图。
  const unknownFigures = question.figures.filter((figure) => figure.role === null
    || (figure.role === 'stem' && figure.option_label !== null && explicitLabelCount(figure.option_label) !== 1))
    .map((figure) => ({ ...figure, role: null }))

  return (
    <article aria-label={`参考题 ${entry.position}`} className={CARD_STYLE}>
      <header className="mb-4 flex flex-wrap items-center gap-2">
        <h2 className="text-lg font-semibold text-slate-900">参考题 {entry.position}</h2>
        <span className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-600">{QUESTION_TYPE_LABELS[question.question_type]}</span>
        <span className="text-xs text-slate-500">{COURSE_LABELS[question.course_scope]}</span>
      </header>
      {question.stem_text ? <QuestionContent text={question.stem_text} className="text-sm leading-7 text-slate-900" /> : null}
      <QuestionFigures value={stemFigures} role="stem" label="题干配图" resolveUrl={resolveUrl} />
      {question.options.map((option, index) => option.label !== null ? (
        <QuestionOptions key={`${option.label}-${index}`} value={[option]} figures={optionFigures.filter((figure) => figure.option_label === option.label)} resolveUrl={resolveUrl} />
      ) : (
        <section key={`unlabelled-${index}`} aria-label={`未标注选项 ${index + 1}`} className="mt-3 rounded-lg bg-slate-50 p-4 text-sm">
          <p className="mb-2 font-medium text-slate-600">未标注选项 {index + 1}</p>
          {option.text ? <QuestionContent text={option.text} /> : <p className="text-amber-800">选项内容缺失，未推断其标签。</p>}
        </section>
      ))}
      {unknownFigures.length ? (
        <div className="mt-4">
          <p className="text-xs text-amber-800">以下配图归属尚未确认，单列供人工核对。</p>
          <QuestionFigures value={unknownFigures} role="unclassified" label="归属未确认配图" resolveUrl={resolveUrl} />
        </div>
      ) : null}
      {question.formulas.length ? (
        <section aria-label="公式补充" className="mt-4 space-y-2 text-sm">
          {question.formulas.map((formula, index) => <QuestionContent key={index} text={formula} />)}
        </section>
      ) : null}
      {question.notes_text ? <section aria-label="备注" className="mt-4 rounded-lg bg-slate-50 p-3 text-sm text-slate-700"><QuestionContent text={question.notes_text} /></section> : null}
      <div className="mt-5 border-t border-slate-200 pt-4">
        <button type="button" className={SECONDARY_BUTTON} aria-expanded={expanded} aria-controls={solutionId} onClick={() => setExpanded((value) => !value)}>
          {expanded ? '收起答案与解析' : '展开答案与解析'}
        </button>
        {expanded ? (
          <section id={solutionId} aria-label="答案与解析" className="mt-4 space-y-4 rounded-lg bg-blue-50 p-4 text-sm">
            <div><h3 className="mb-2 font-semibold">答案</h3>{question.answer_text ? <QuestionContent text={question.answer_text} /> : <p className="text-slate-500">未提供答案</p>}</div>
            <div><h3 className="mb-2 font-semibold">解析</h3>{question.solution_text ? <QuestionContent text={question.solution_text} /> : <p className="text-slate-500">未提供解析</p>}</div>
            <QuestionFigures value={solutionFigures} role="solution" label="解析配图" resolveUrl={resolveUrl} />
          </section>
        ) : null}
      </div>
    </article>
  )
}
