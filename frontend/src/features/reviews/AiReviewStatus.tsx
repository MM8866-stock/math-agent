import type { AiReviewCheckName, AiReviewDto, AiReviewFieldName, AiReviewFieldState } from '@/lib/api'

interface AiReviewStatusProps {
  review?: AiReviewDto | null
}

const CHECK_LABELS: Record<AiReviewCheckName, string> = {
  source_completeness: '来源材料完整性',
  question_completeness: '题目完整性',
  figure_correspondence: '配图对应关系',
  transcription: '原文转写',
  options_and_formulas: '选项与公式',
  answer_presence: '答案是否齐备',
  solution_presence: '解析是否齐备',
  solvable: '题目可解性',
  answer_correctness: '答案正确性',
  solution_consistency: '解析一致性',
}

const FIELD_LABELS: Record<AiReviewFieldName, string> = {
  stem_text: '题干',
  options_json: '选项',
  answer_text: '答案字段',
  solution_text: '解析字段',
  figures: '配图',
}

const FIELD_STATES: Record<AiReviewFieldState, string> = {
  ok: '正常',
  missing: '缺失',
  misplaced: '错位',
  incorrect: '内容有误',
  uncertain: '待确认',
  not_applicable: '不适用',
}

const CONTENT_CONCERNS = {
  source_completeness: { incomplete: '来源材料不完整', uncertain: '来源材料完整性待确认' },
  transcription: { needs_correction: '原文转写需修正', uncertain: '原文转写待确认' },
  figure_correspondence: { mismatched: '题图不对应', uncertain: '题图对应关系待确认' },
  answer_correctness: { incorrect: '答案不正确', uncertain: '答案正确性待确认', not_checked: '答案正确性未检查' },
  solution_consistency: { inconsistent: '解析不一致', uncertain: '解析一致性待确认', not_checked: '解析一致性未检查' },
} satisfies Partial<Record<AiReviewCheckName, Record<string, string>>>

const SOURCE_STATES: Record<string, string> = {
  selected: '已选取', source_absent: '标记原文无此内容', not_selected: '未选取', unknown: '未知',
  present: '原图有此内容', absent: '原图无此内容', uncertain: '原图内容待确认',
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.flatMap((item) => {
    const entry = record(item)
    return entry ? [entry] : []
  }) : []
}

function fieldLabel(value: unknown): string {
  const field = text(value)
  return Object.prototype.hasOwnProperty.call(FIELD_LABELS, field)
    ? FIELD_LABELS[field as AiReviewFieldName]
    : field || '未指定字段'
}

function Evidence({ value }: { value: unknown }) {
  const evidence = record(value)
  const observation = text(evidence?.observation)
  const images = Array.isArray(evidence?.image_ids) ? evidence.image_ids.map(text).filter(Boolean) : []
  return <p className="mt-1 whitespace-pre-wrap break-words text-xs">
    {observation || '未提供可读证据，请对照来源材料核对。'}
    {images.length ? <span className="ml-2">来源图：{images.join('、')}</span> : null}
  </p>
}

function correctionValue(value: unknown): string {
  if (typeof value === 'string') return value
  return record(value) ? JSON.stringify(value, null, 2) : '未提供可读建议值'
}

function compactResult(value: unknown): Record<string, unknown> | null {
  const result = record(value)
  return result && record(result.content_checks) && record(result.source_content) && record(result.field_checks)
    && Array.isArray(result.corrections) && Array.isArray(result.source_conflicts) && Array.isArray(result.issues)
    && record(result.generated_content) ? result : null
}

function CompactReviewResult({ result, passed, hasOtherIssues }: { result: Record<string, unknown>; passed: boolean; hasOtherIssues: boolean }) {
  const fields = record(result.field_checks)
  const fieldConcerns = (Object.keys(FIELD_LABELS) as AiReviewFieldName[]).flatMap((field) => {
    const state = text(fields?.[field])
    return state && state !== 'ok' && state !== 'not_applicable'
      ? [{ field, state: FIELD_STATES[state as AiReviewFieldState] || '状态待确认' }]
      : []
  })
  const content = record(result.content_checks)
  const contentConcerns = Object.entries(CONTENT_CONCERNS).flatMap(([name, states]) => {
    const label = (states as Record<string, string>)[text(content?.[name])]
    return label ? [label] : []
  })
  const sourceContent = record(result.source_content)
  const uncertainSources = ['answer', 'solution'].filter((field) => sourceContent?.[field] === 'uncertain')
  const corrections = records(result.corrections)
  const conflicts = records(result.source_conflicts)
  const issues = records(result.issues)
  const confirmed = issues.filter((issue) => issue.certainty === 'confirmed')
  const uncertain = issues.filter((issue) => issue.certainty !== 'confirmed')
  const generated = record(result.generated_content)
  const generatedFields = (['answer_text', 'solution_text'] as const).filter((field) => record(generated?.[field])?.source === 'ai_generated')
  const hasConcerns = fieldConcerns.length || contentConcerns.length || uncertainSources.length || corrections.length || conflicts.length || issues.length

  return <div className="mt-2 space-y-3">
    <p className="text-xs">内容正确性与字段是否齐全分别核对；原文修正建议不代表已修复，来源冲突不代表已更新来源状态。</p>
    {fieldConcerns.length ? <section aria-label="字段检查异常">
      <h4 className="font-medium">字段缺失、错位与其他异常</h4>
      <ul className="mt-1 list-disc pl-5">{fieldConcerns.map(({ field, state }) => <li key={field}>{FIELD_LABELS[field]}：{state}</li>)}</ul>
    </section> : null}
    {contentConcerns.length ? <section aria-label="内容检查异常">
      <h4 className="font-medium">内容检查异常与未检查项</h4>
      <ul className="mt-1 list-disc pl-5">{contentConcerns.map((label) => <li key={label}>{label}</li>)}</ul>
    </section> : null}
    {uncertainSources.length ? <p>来源内容待确认：{uncertainSources.map((field) => field === 'answer' ? '答案' : '解析').join('、')}</p> : null}
    {corrections.length ? <section aria-label="原文修正建议">
      <h4 className="font-medium">原文修正建议（建议，未自动应用）</h4>
      <p className="mt-1 text-xs">以下建议来自原图转录或字段归位，不是 AI 补写；不会自动修改已保存内容。</p>
      <ul className="mt-1 space-y-2">{corrections.map((correction, index) => <li key={`${text(correction.field)}:${index}`}>
        <p className="break-words">{fieldLabel(correction.field)}：{text(correction.reason) || '请对照原图核对修正建议。'}</p>
        <details className="mt-1">
          <summary className="cursor-pointer text-xs">建议内容与原图证据（未自动应用）</summary>
          <pre className="mt-1 whitespace-pre-wrap break-words text-xs">{correctionValue(correction.value)}</pre>
          <Evidence value={correction.evidence} />
        </details>
      </li>)}</ul>
    </section> : null}
    {conflicts.length ? <section aria-label="来源状态冲突">
      <h4 className="font-medium">来源状态冲突（未自动修改）</h4>
      <ul className="mt-1 space-y-2">{conflicts.map((conflict, index) => <li key={`${text(conflict.field)}:${index}`}>
        <p className="break-words">{conflict.field === 'bundle.answer_state' ? '答案来源' : conflict.field === 'bundle.solution_state' ? '解析来源' : fieldLabel(conflict.field)}：声明为“{SOURCE_STATES[text(conflict.declared)] || '未知'}”，原图观察为“{SOURCE_STATES[text(conflict.observed)] || '待确认'}”</p>
        <Evidence value={conflict.evidence} />
      </li>)}</ul>
    </section> : null}
    {([{ label: '已确认问题', items: confirmed }, { label: '待人工确认', items: uncertain }]).map(({ label, items }) => items.length ? <section key={label} aria-label={label}>
      <h4 className="font-medium">{label}</h4>
      <ul className="mt-1 space-y-2">{items.map((issue, index) => <li key={`${text(issue.code)}:${index}`}>
        <p className="break-words">{fieldLabel(issue.field)}：{text(issue.message) || '请对照来源材料核对。'}{text(issue.code) ? <span className="ml-2 font-mono text-xs">（{text(issue.code)}）</span> : null}</p>
        <Evidence value={issue.evidence} />
      </li>)}</ul>
    </section> : null)}
    {generatedFields.length ? <p className="text-xs">本次审核记录含 AI 生成内容：{generatedFields.map((field) => FIELD_LABELS[field]).join('、')}。实际已保存内容的来源以答案、解析旁的来源标记为准，此处不重复展示生成正文。</p> : null}
    {!passed && !hasConcerns && !hasOtherIssues ? <p>未提供具体疑问，请对照来源材料核对。</p> : null}
  </div>
}

function statusLabel(status: unknown): string {
  switch (status) {
    case 'passed': return 'AI审核通过'
    case 'needs_review': return 'AI审核发现疑问，需人工二次审核'
    case 'failed': return 'AI审核失败，未确认通过'
    case 'stale': return 'AI审核结果已过期，不能代表当前内容'
    default: return 'AI审核状态未知，未确认通过'
  }
}

/** 独立于历史双路识别的只读审核摘要，不参与按钮权限或审核门禁。 */
export function AiReviewStatus({ review }: AiReviewStatusProps) {
  const data = record(review)
  if (!data) return null

  const result = compactResult(data.result)
  const compactIssues = records(result?.issues)
  const issues = Array.isArray(data.issues) ? data.issues.flatMap((value) => {
    const issue = record(value)
    if (!issue) return []
    const code = text(issue.code)
    const message = text(issue.message)
    if (result && compactIssues.some((item) => text(item.code) === code && text(item.message) === message)) return []
    return code || message ? [{ code, message: message || '此项存在疑问，请对照来源材料核对。' }] : []
  }) : []
  const checks = record(data.checks)
  const concerns = (Object.keys(CHECK_LABELS) as AiReviewCheckName[]).flatMap((code) => {
    const value = checks?.[code]
    if (value === undefined || value === null) return []
    const check = record(value)
    const status = check ? text(check.status) : text(value)
    if (status === 'passed') return []
    return [{
      code,
      label: CHECK_LABELS[code],
      status: status === 'failed' ? '未通过' : status === 'uncertain' ? '不确定' : '状态待确认',
      evidence: check ? text(check.evidence) : '',
    }]
  })
  const model = record(data.model)
  const modelName = text(model?.model_name)
  const reviewedAt = text(data.reviewed_at)
  const metadata = [modelName ? `模型：${modelName}` : '', reviewedAt ? `审核时间：${reviewedAt}` : ''].filter(Boolean).join(' · ')
  const passed = data.status === 'passed'

  return (
    <section aria-label="AI审核" className={`mt-4 rounded-lg border p-3 text-sm ${passed ? 'border-emerald-200 bg-emerald-50 text-emerald-950' : 'border-amber-200 bg-amber-50 text-amber-950'}`}>
      <h3 className="font-semibold">{statusLabel(data.status)}</h3>
      <p className="mt-1 text-xs">以下是已保存内容的AI审核记录，不包含未保存修改；审核状态与答案、解析的生成来源分别展示。</p>
      {metadata ? <p className="mt-1 break-words text-xs">{metadata}</p> : null}
      {result ? <CompactReviewResult result={result} passed={passed} hasOtherIssues={issues.length > 0} /> : null}
      {issues.length ? <ul aria-label={result ? '其他审核疑问' : 'AI审核疑问'} className="mt-2 list-disc space-y-1 pl-5">
        {issues.map((issue, index) => <li key={`${issue.code}:${index}`} className="break-words">{issue.message}{issue.code ? <span className="ml-2 font-mono text-xs">（{issue.code}）</span> : null}</li>)}
      </ul> : null}
      {!result && concerns.length ? <details className="mt-2">
        <summary className="cursor-pointer font-medium">检查疑问与证据（{concerns.length}项）</summary>
        <ul className="mt-2 space-y-2">
          {concerns.map((check) => <li key={check.code} className="break-words">
            <p>{check.label}：{check.status}<span className="ml-2 font-mono text-xs">（{check.code}）</span></p>
            <p className="mt-1 whitespace-pre-wrap text-xs">{check.evidence || '未提供可读证据，请对照来源材料核对。'}</p>
          </li>)}
        </ul>
      </details> : null}
      {!result && !passed && !issues.length && !concerns.length ? <p className="mt-2">未提供具体疑问，请对照来源材料核对。</p> : null}
    </section>
  )
}
