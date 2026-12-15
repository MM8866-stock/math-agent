// 模块职责：在单题详情页只读展示已导入的有效 AI（试评）解析，不重复展示题干选项与原解析文本。
'use client'

import { useId } from 'react'

import { QuestionContent } from '@/components/QuestionContent'
import type { PaperPilotSolution } from '@/lib/api'

const KNOWLEDGE_ROLES: Record<string, string> = {
  core: '核心',
  auxiliary: '辅助',
  tool: '工具',
}

function NoteBlock({ title, text }: { title: string; text?: string | null }) {
  if (!text?.trim()) return null
  return (
    <div className="space-y-1">
      <h4 className="text-xs font-semibold text-slate-500">{title}</h4>
      <QuestionContent text={text} className="text-sm leading-7 text-slate-800" />
    </div>
  )
}

/** 展示单题命中的导入 AI 解析（答案、切入点、步骤、验算、易错、修正与复核），不重复原文。 */
export function ImportedPilotSolution({ pilot }: { pilot: PaperPilotSolution }) {
  const id = useId()
  const reviewReasons = pilot.review_reasons ?? []
  const steps = pilot.steps ?? []
  const knowledge = pilot.knowledge ?? []
  const methods = pilot.methods ?? []
  const difficulty = pilot.difficulty ?? []
  const catalogGap = pilot.review_owner === '目录缺项'
  const pendingReview = !catalogGap && Boolean(pilot.review_owner || reviewReasons.length)
  const unknownDimensions = difficulty.filter((dim) => dim.score == null || !dim.level).length
  const hasMetadataSummary = Boolean(knowledge.length || methods.length || difficulty.length)
  const topics = [...knowledge, ...methods.map((item) => ({ ...item, role: '方法' }))]

  function jumpToStep(step: number) {
    const target = document.getElementById(`${id}-step-${step}`)
    target?.focus({ preventScroll: true })
    target?.scrollIntoView?.({ block: 'center' })
  }

  return (
    <section
      aria-label="导入 AI 解析"
      className="question-math-layout mt-4 min-w-0 space-y-4 rounded-xl border border-teal-200/80 bg-white p-4 shadow-2xs [overflow-wrap:anywhere] sm:p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-900">导入 AI 解析</h3>
          {pilot.correction && (
            <span className="rounded-md bg-teal-50 px-2 py-0.5 text-xs font-medium text-teal-800">解析已修订</span>
          )}
          {pilot.review_owner && (
            <span className={`rounded-md px-2 py-0.5 text-xs font-medium ${catalogGap ? 'bg-sky-50 text-sky-800' : 'bg-amber-50 text-amber-800'}`}>
              {pilot.review_owner}
            </span>
          )}
        </div>
        <span className="text-xs text-slate-500">
          {[pilot.batch, pilot.n ? `批内序号 ${pilot.n}` : null, `v${pilot.version}`].filter(Boolean).join(' · ')}
        </span>
      </div>

      {(pilot.review_owner || reviewReasons.length > 0) && (
        <div className={`space-y-1.5 rounded-lg border p-3 text-sm ${catalogGap ? 'border-sky-200 bg-sky-50 text-sky-900' : 'border-amber-200 bg-amber-50 text-amber-900'}`}>
          {pilot.review_owner && <p className="font-medium">{pilot.review_owner}</p>}
          {reviewReasons.map((text, index) => (
            <QuestionContent key={index} text={text} className="leading-6" />
          ))}
          {catalogGap && <p className="text-xs text-sky-800">仅知识点映射待补，不属于原题问题。</p>}
        </div>
      )}

      {pilot.correction && (
        <section aria-label="修订解析" className="space-y-3 rounded-xl border border-teal-200 bg-teal-50/50 p-4">
          <h4 className="text-sm font-semibold text-teal-900">修订解析</h4>
          {pilot.correction.title?.trim() ? (
            <QuestionContent text={pilot.correction.title} className="text-sm font-semibold text-slate-900" />
          ) : null}
          <NoteBlock title="原解析的问题" text={pilot.correction.problem} />
          <NoteBlock title="修正方法" text={pilot.correction.fix} />
          {pilot.correction.explanation?.trim() ? (
            <QuestionContent text={pilot.correction.explanation} className="text-sm leading-7 text-slate-900" />
          ) : null}
          <NoteBlock title="修订复算" text={pilot.correction.verification} />
        </section>
      )}

      <div className="space-y-1.5 rounded-xl bg-indigo-50/70 p-4">
        <h4 className="text-xs font-semibold text-indigo-900">
          {pendingReview ? '参考答案 · 待核对' : '参考答案'}
        </h4>
        <QuestionContent
          text={pilot.answer?.trim() || '材料不足，暂不能确定答案。'}
          className="text-sm leading-7 text-slate-950"
        />
      </div>

      <NoteBlock title="切入点" text={pilot.entry} />

      <div className="space-y-2">
        <h4 className="text-xs font-semibold text-slate-500">解题步骤</h4>
        {steps.length > 0 ? (
          <ol className="space-y-2.5">
            {steps.map((text, index) => (
              <li
                key={index}
                id={`${id}-step-${index + 1}`}
                tabIndex={-1}
                className="flex gap-3 rounded-lg bg-slate-50 p-3 text-sm leading-7 text-slate-900 focus:outline-2 focus:outline-offset-2 focus:outline-teal-600"
              >
                <span className="mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-teal-50 text-xs font-semibold text-teal-800">
                  {index + 1}
                </span>
                <div className="min-w-0 flex-1">
                  <QuestionContent text={text} />
                </div>
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-sm text-slate-500">暂无完整推导，不能据此确认答案。</p>
        )}
      </div>

      <NoteBlock title="验算" text={pilot.verification} />
      <NoteBlock title="易错点" text={pilot.pitfall} />

      {pilot.recheck?.trim() ? (
        pilot.correction ? (
          <details className="text-sm">
            <summary className="w-fit cursor-pointer font-medium text-teal-800 hover:text-teal-950">
              二次复核记录 · 解析问题已修正
            </summary>
            <div className="mt-2 rounded-lg bg-slate-50 p-3">
              <NoteBlock title="历史记录，仅供对照" text={pilot.recheck} />
            </div>
          </details>
        ) : (
          <NoteBlock title="二次复核" text={pilot.recheck} />
        )
      ) : null}

      {hasMetadataSummary && (
        <details className="rounded-lg border border-slate-200 bg-slate-50/60 p-3 text-sm">
          <summary className="w-fit cursor-pointer font-medium text-slate-700 hover:text-slate-950">
            导入 AI 知识点、方法与八维难度
            {difficulty.length > 0 && (
              <span className="ml-2 text-xs font-normal text-slate-500">
                {pilot.score == null || unknownDimensions > 0 ? '难度待定' : `估计难度 ${pilot.score} / 100`}
              </span>
            )}
            <span className="ml-1 text-xs font-normal text-slate-500">（仅供参考）</span>
          </summary>
          <div className="mt-3 space-y-4">
            {topics.length > 0 && (
              <div className="space-y-2">
                <h4 className="text-xs font-semibold text-slate-500">知识点与方法</h4>
                <ul className="space-y-2">
                  {topics.map((item, index) => (
                    <li key={index} className="flex items-start gap-2 text-sm">
                      <span className="mt-0.5 shrink-0 rounded bg-slate-200/80 px-1.5 py-0.5 text-xs font-medium text-slate-700">
                        {KNOWLEDGE_ROLES[item.role] ?? item.role}
                      </span>
                      <div className="min-w-0 flex-1">
                        <QuestionContent text={item.name} className="font-medium text-slate-900" />
                        {item.note?.trim() ? <QuestionContent text={item.note} className="text-xs text-slate-600" /> : null}
                      </div>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {difficulty.length > 0 && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h4 className="text-xs font-semibold text-slate-500">八维难度</h4>
                  <span className="text-xs text-slate-500">
                    {unknownDimensions > 0
                      ? `${unknownDimensions} 个维度待核对，暂不计算总分`
                      : pilot.score == null
                        ? '暂无可用总分'
                        : '未校准估计分，不代表实际得分率'}
                  </span>
                </div>
                <div className="grid gap-2 sm:grid-cols-2">
                  {difficulty.map((dim) => {
                    const step = Number(/^step:(\d+)$/.exec(dim.evidence_ref)?.[1])
                    const level = dim.score != null ? dim.level : null
                    const canJump = step > 0 && step <= steps.length
                    return (
                      <div key={dim.key} className="space-y-1 rounded-lg border border-slate-200 bg-white p-3">
                        <div className="flex items-center justify-between gap-2 text-xs">
                          <strong className="text-slate-800">{dim.name}</strong>
                          <span className="text-slate-600">
                            {level ?? '待定'} · {dim.score ?? '—'} / {dim.max_score}
                          </span>
                        </div>
                        {canJump ? (
                          <a
                            href={`#${id}-step-${step}`}
                            onClick={(event) => {
                              event.preventDefault()
                              jumpToStep(step)
                            }}
                            className="inline-block text-xs font-medium text-teal-700 hover:underline"
                          >
                            步骤 {step} ↗
                          </a>
                        ) : dim.evidence_ref ? (
                          <p className="text-xs text-slate-500">依据：{dim.evidence_ref}</p>
                        ) : null}
                        {dim.note?.trim() ? <QuestionContent text={dim.note} className="text-xs leading-6 text-slate-600" /> : null}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
          </div>
        </details>
      )}
    </section>
  )
}
