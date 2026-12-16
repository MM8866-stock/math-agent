import type {
  AssessmentSummary, MetadataAssessmentDto, MetadataDimensionScore, MetadataDimensionView,
  MetadataKnowledgeEntry, QuestionMetadataDto,
} from '@/lib/api/question-metadata'
import {
  isMatrixV2Scheme, metadataDifficultySummary, metadataDifficultyTierLabel,
  metadataEvidenceLabel, metadataEvidenceSteps, metadataRoleLabel,
} from '@/lib/view-models/question-metadata'
import { reviewDimensions } from './MetadataReviewForm'

const expired = (state: MetadataDimensionView) => state.stale || state.applicability === 'stale'
function confirmed(state: MetadataDimensionView) {
  return state.review_status === 'confirmed' && state.current_assessment && !expired(state) && !state.legacy
}

export function metadataDescription(view: QuestionMetadataDto | null) {
  const parts = []
  if (view) {
    const { knowledge, difficulty } = view.dimensions
    if (confirmed(knowledge)) {
      const count = knowledge.entries?.filter((entry) => entry.role === 'core').length
      parts.push(count ? `已确认 ${count} 项核心知识` : '知识点已确认')
    }
    if (confirmed(difficulty)) {
      const detail = difficulty.difficulty
      const current = difficulty.current_assessment
      const scheme = detail?.scheme ?? current?.difficulty_scheme ?? null
      if (isMatrixV2Scheme(scheme, detail?.dimensions)) {
        const label = metadataDifficultyTierLabel(detail ? detail.label : current?.difficulty_label)
        parts.push(`已确认难度 ${label}（未校准）`)
      } else {
        const score = detail ? detail.final_score : current?.difficulty_final_score
        parts.push(score == null ? '难度已确认' : `已确认难度 ${score}${difficulty.calibration_status === 'calibrated' ? '' : '（未校准）'}`)
      }
    }
  }
  return parts.join(' · ') || (view?.latest_run ? '查看知识点、难度明细与复核记录' : '选择课程范围后生成难度与知识点建议')
}

function Knowledge({ entries }: { entries?: MetadataKnowledgeEntry[] | null }) {
  if (!entries?.length) return <p>暂无知识点明细</p>
  return <ul className="divide-y divide-slate-100">{entries.map((entry, index) => {
    const name = 'name' in entry && typeof entry.name === 'string' ? entry.name.trim() : ''
    const role = entry.category === 'method' ? '方法' : entry.category === 'pitfall' ? '易错点' : metadataRoleLabel(entry.role)
    return <li key={`${entry.stable_id}:${index}`} className="grid grid-cols-[auto_minmax(0,1fr)] items-start gap-2 py-1.5">
      <span className={`rounded px-2 py-0.5 text-xs ${entry.role === 'core' ? 'bg-sky-100 text-sky-900' : 'bg-slate-100 text-slate-700'}`}>{role}</span>
      <div><span className="font-medium">{name || entry.stable_id}</span>{entry.sub_question && <span className="ml-2 text-slate-600">小问 {entry.sub_question}</span>}
        {entry.evidence?.map((item, i) => <p key={i} className="text-xs leading-5 text-slate-500">{metadataEvidenceLabel(item.type)}：{item.ref}</p>)}
      </div>
    </li>
  })}</ul>
}

function Scores({ rows, matrixV2 }: { rows: MetadataDimensionScore[]; matrixV2: boolean }) {
  if (matrixV2) {
    return <table className="w-full table-fixed text-left text-sm">
      <caption className="pb-2 text-left font-medium">三维难度明细</caption>
      <thead className="text-xs text-slate-500"><tr className="max-sm:grid max-sm:grid-cols-[60%_40%]">
        <th scope="col" className="sm:w-1/4">维度</th><th scope="col" className="sm:w-[16%]">等级</th>
        <th scope="col" className="hidden sm:table-cell">依据</th>
      </tr></thead>
      <tbody>{rows.map((row) => <tr key={row.key} className="border-t border-slate-200 max-sm:grid max-sm:grid-cols-[60%_40%]">
        <th scope="row" className="py-2 font-medium">{row.name || row.key}</th>
        <td className="py-2">{row.uncertain ? '不确定' : row.level ?? '待定'}</td>
        <td className="col-span-full pb-2 text-xs leading-5 text-slate-600 sm:pt-2">
          {row.note && <p>{row.note}</p>}
          {row.evidence_ref ? <p>{metadataEvidenceLabel(row.evidence_type)}：{row.evidence_ref}</p> : !row.note && '未提供依据'}
        </td>
      </tr>)}</tbody>
    </table>
  }
  return <table className="w-full table-fixed text-left text-sm">
    <caption className="pb-2 text-left font-medium">八维难度明细</caption>
    <thead className="text-xs text-slate-500"><tr className="max-sm:grid max-sm:grid-cols-[36%_24%_40%]">
      <th scope="col" className="sm:w-1/5">维度</th><th scope="col" className="sm:w-[14%]">等级</th>
      <th scope="col" className="sm:w-1/4">得分 / 满分</th><th scope="col" className="hidden sm:table-cell">依据</th>
    </tr></thead>
    <tbody>{rows.map((row) => <tr key={row.key} className="border-t border-slate-200 max-sm:grid max-sm:grid-cols-[36%_24%_40%]">
      <th scope="row" className="py-2 font-medium">{row.name || row.key}</th>
      <td className="py-2">{row.uncertain ? '不确定' : row.level ?? '未知'}</td>
      <td className="py-2 tabular-nums">{row.uncertain || row.score == null ? '未知' : row.score} / {row.max_score ?? '未知'}</td>
      <td className="col-span-full pb-2 text-xs leading-5 text-slate-600 sm:pt-2">
        {row.note && <p>{row.note}</p>}
        {row.evidence_ref ? <p>{metadataEvidenceLabel(row.evidence_type)}：{row.evidence_ref}</p> : !row.note && '未提供依据'}
      </td>
    </tr>)}</tbody>
  </table>
}

function Difficulty({ result, rows, compact }: {
  result: Pick<AssessmentSummary, 'difficulty_final_score' | 'difficulty_total_score' | 'calibration_status' | 'difficulty_label' | 'difficulty_scheme'>
  rows?: MetadataDimensionScore[] | null
  compact?: boolean
}) {
  const matrixV2 = isMatrixV2Scheme(result.difficulty_scheme, rows)
  if (matrixV2) {
    return <div className="space-y-2">
      <div className="flex flex-wrap items-baseline gap-x-3">
        <strong className="text-amber-800">{metadataDifficultySummary(result, rows)}</strong>
        <span className="text-xs text-slate-500">先按数学思维与运算复杂度查表，再按知识广度调整档位。</span>
      </div>
      {rows?.length ? compact ? <details><summary className="cursor-pointer">查看已确认的难度明细</summary><Scores rows={rows} matrixV2 /></details> : <Scores rows={rows} matrixV2 /> : null}
    </div>
  }
  const calibrated = result.calibration_status === 'calibrated'
  return <div className="space-y-2">
    <div className="flex flex-wrap items-baseline gap-x-3">
      <strong className={calibrated ? 'text-slate-900' : 'text-amber-800'}>{calibrated ? '已校准难度分' : '未校准估计分'}：{result.difficulty_final_score ?? '未知'}</strong>
      {calibrated && result.difficulty_label && <span>{result.difficulty_label}</span>}
      {result.difficulty_total_score != null && <span className="text-xs text-slate-500">原始总分：{result.difficulty_total_score}</span>}
    </div>
    {rows?.length ? compact ? <details><summary className="cursor-pointer">查看已确认的难度明细</summary><Scores rows={rows} matrixV2={false} /></details> : <Scores rows={rows} matrixV2={false} /> : null}
  </div>
}

// 方法和易错点只属于本次分析证据。
function tags(items: unknown) {
  if (!Array.isArray(items)) return []
  return items.flatMap((item: unknown) => {
    if (!item || typeof item !== 'object') return []
    const name = 'name' in item && typeof item.name === 'string' ? item.name.trim() : ''
    const id = 'stable_id' in item && typeof item.stable_id === 'string' ? item.stable_id : ''
    const sub = 'sub_question' in item && typeof item.sub_question === 'string' ? item.sub_question : ''
    return name || id ? [`${name || id}${sub ? `（小问 ${sub}）` : ''}`] : []
  })
}

function RunEvidence({ assessment }: { assessment: MetadataAssessmentDto }) {
  const evidence = assessment.evidence
  const steps = metadataEvidenceSteps(evidence)
  const methods = tags(evidence && typeof evidence === 'object' && 'methods' in evidence && evidence.methods)
  const pitfalls = tags(evidence && typeof evidence === 'object' && 'pitfalls' in evidence && evidence.pitfalls)
  if (!methods.length && !pitfalls.length && !steps.length && !assessment.issues?.length) return null
  return <section className="space-y-1 text-sm">
    <h4 className="font-medium">本次分析参考</h4>
    {methods.length > 0 && <p>方法：{methods.join('、')}</p>}
    {pitfalls.length > 0 && <p>易错点：{pitfalls.join('、')}</p>}
    {assessment.issues?.map((issue, index) => <p key={index} className="text-amber-800">{issue.reason}；建议：{issue.action}</p>)}
    {steps.length > 0 && <details className="text-slate-600">
      <summary className="cursor-pointer">查看推导与来源（{steps.length} 步）</summary>
      {steps.map((step) => <p key={step.id}>{step.id} · {metadataEvidenceLabel(step.type)}：{step.action}</p>)}
    </details>}
  </section>
}

export function MetadataSummary({ view, assessment }: { view: QuestionMetadataDto; assessment: MetadataAssessmentDto | null }) {
  const pending = reviewDimensions(view)
  const { knowledge, difficulty } = view.dimensions
  const stale = (['knowledge', 'difficulty'] as const).filter((key) => expired(view.dimensions[key]))
  const freshSuggestion = stale.some((key) => view.dimensions[key].fresh_suggestion)
  const current = difficulty.current_assessment
  const detail = difficulty.difficulty
  function suggestion(key: 'knowledge' | 'difficulty') {
    const state = view.dimensions[key]
    if (expired(state) && !state.fresh_suggestion) return null
    const latest = state.latest_suggestion
    if (latest && pending.includes(key)) return {
      result: latest, run: latest.id === assessment?.assessment_id ? assessment : null,
      projected: latest.id === state.current_assessment?.id,
    }
    // 运行明细可能先于元数据刷新返回，仅作建议。
    if (!latest && !state.current_assessment && state.review_status === 'none' && assessment) {
      return { result: assessment, run: assessment, projected: false }
    }
    return null
  }
  const k = suggestion('knowledge')
  const diff = suggestion('difficulty')
  const entries = k?.run?.knowledge_entries ?? (k?.projected ? knowledge.entries : null)
  const rows = diff?.run?.difficulty_dimensions ?? (diff?.projected ? detail?.dimensions : null)
  return <>
    {(view.legacy || knowledge.legacy || difficulty.legacy) && <p className="text-sm text-amber-800">历史元数据，未按新规则验证；不能视为本次分析确认结果。</p>}
    {stale.length > 0 && <p className="text-sm text-amber-800">{stale.map((key) => key === 'knowledge' ? '知识点' : '难度').join('、')}旧结果已过期，不再适用于当前题目。{stale.some((key) => view.dimensions[key].fresh_suggestion) ? '请复核下方新建议。' : '请重新分析。'}</p>}
    {(confirmed(knowledge) || confirmed(difficulty)) && <section aria-label="当前确认结果" className="space-y-2 text-sm">
      <h4 className="font-semibold text-emerald-800">当前确认结果</h4>
      {confirmed(knowledge) && <Knowledge entries={knowledge.entries} />}
      {confirmed(difficulty) && current && <Difficulty result={detail ? {
        calibration_status: difficulty.calibration_status, difficulty_final_score: detail.final_score,
        difficulty_total_score: detail.total_score, difficulty_label: detail.label,
        difficulty_scheme: detail.scheme ?? current.difficulty_scheme ?? null,
      } : current} rows={detail?.dimensions} compact={Boolean(rows?.length)} />}
    </section>}
    {(['knowledge', 'difficulty'] as const).map((key) => view.dimensions[key].review_status === 'skipped' &&
      <p key={key} className="text-sm text-slate-500">{key === 'knowledge' ? '知识点' : '难度'}已跳过</p>)}
    {(k || diff) && <section aria-label="分析建议" className="space-y-3 rounded-lg border border-amber-200 p-3 text-sm">
      <h4 className="font-semibold text-amber-800">{view.generated_with_solution ? 'AI 生成结果 · 待人工确认' : '待确认建议 · 尚未应用'}</h4>
      {k && knowledge.auto_filled && <p>知识点已自动补入</p>}
      {k && <Knowledge entries={entries} />}
      {diff && difficulty.auto_filled && <p>难度评估已自动补入</p>}
      {diff && <Difficulty result={{
        ...diff.result,
        difficulty_scheme: diff.result.difficulty_scheme ?? diff.run?.difficulty_scheme ?? (diff.projected ? detail?.scheme : null) ?? null,
      }} rows={rows} />}
    </section>}
    {assessment && (!stale.length || freshSuggestion) && <RunEvidence assessment={assessment} />}
  </>
}
