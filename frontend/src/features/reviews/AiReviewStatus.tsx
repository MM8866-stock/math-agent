import type { AiReviewCheckName, AiReviewDto } from '@/lib/api'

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

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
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

  const issues = Array.isArray(data.issues) ? data.issues.flatMap((value) => {
    const issue = record(value)
    if (!issue) return []
    const code = text(issue.code)
    const message = text(issue.message)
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
      {issues.length ? <ul aria-label="AI审核疑问" className="mt-2 list-disc space-y-1 pl-5">
        {issues.map((issue, index) => <li key={`${issue.code}:${index}`} className="break-words">{issue.message}{issue.code ? <span className="ml-2 font-mono text-xs">（{issue.code}）</span> : null}</li>)}
      </ul> : null}
      {concerns.length ? <details className="mt-2">
        <summary className="cursor-pointer font-medium">检查疑问与证据（{concerns.length}项）</summary>
        <ul className="mt-2 space-y-2">
          {concerns.map((check) => <li key={check.code} className="break-words">
            <p>{check.label}：{check.status}<span className="ml-2 font-mono text-xs">（{check.code}）</span></p>
            <p className="mt-1 whitespace-pre-wrap text-xs">{check.evidence || '未提供可读证据，请对照来源材料核对。'}</p>
          </li>)}
        </ul>
      </details> : null}
      {!passed && !issues.length && !concerns.length ? <p className="mt-2">未提供具体疑问，请对照来源材料核对。</p> : null}
    </section>
  )
}
