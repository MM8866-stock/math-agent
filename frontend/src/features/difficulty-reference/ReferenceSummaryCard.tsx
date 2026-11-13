// 模块职责：本人参考批次的固定数量与未知覆盖展示，不显示原评分层或来源题号。

import Link from 'next/link'
import type { ReferenceSummary } from './types'
import { CARD_STYLE, COURSE_LABELS, COVERAGE_LABELS, countText, displayCreatedAt, LINK_STYLE } from './view-models'

export function ReferenceSummaryCard({ summary, primary = false }: { summary: ReferenceSummary; primary?: boolean }) {
  return (
    <section aria-label={primary ? '本次参考批次' : '历史参考批次'} className={CARD_STYLE}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="font-semibold text-slate-900">{COURSE_LABELS[summary.course_scope]} · 本人参考批次</h3>
          <p className="mt-1 text-sm text-slate-600">{countText(summary.actual_count, summary.shortfall_count)}</p>
          <p className="mt-1 text-xs text-slate-500">建立于 {displayCreatedAt(summary.created_at)}</p>
        </div>
        <Link href={`/difficulty-calibration/${summary.id}`} className={LINK_STYLE}>
          {primary ? '开始本人盲审' : '继续本人盲审'}
        </Link>
      </div>
      <details className="mt-4 border-t border-slate-100 pt-3 text-sm">
        <summary className="cursor-pointer font-medium text-slate-700">查看抽样覆盖与未知数量</summary>
        <p className="mt-2 text-xs text-slate-500">下列为覆盖计数，不是难度评级。未知信息仍保留为未知。</p>
        <dl className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {summary.coverage.map((coverage) => (
            <div key={coverage.axis} className="rounded-lg bg-slate-50 p-3">
              <dt className="font-medium text-slate-700">{COVERAGE_LABELS[coverage.axis]}</dt>
              <dd className="mt-1 text-xs leading-5 text-slate-600">
                已覆盖 {coverage.covered_strata_count} / {coverage.candidate_strata_count}，未覆盖 {coverage.uncovered_strata_count}
                <br />
                未知候选 {coverage.unknown_candidate_count}，未知抽样 {coverage.unknown_sample_count}
              </dd>
            </div>
          ))}
        </dl>
      </details>
    </section>
  )
}
