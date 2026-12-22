import { actions, failureReasons, fields, issues, outcomes, repairRules, statuses } from './ai-review-display.generated'

export type AiReviewIssueType = typeof issues[number]
export type AiReviewFailureReason = typeof failureReasons[number]

export interface AiReviewDisplayItem {
  field?: typeof fields[number]
  issue_type?: AiReviewIssueType
  action: typeof actions[number]
  outcome: typeof outcomes[number]
  before?: unknown
  after?: unknown
  evidence?: { image_ids: string[]; observation: string }
  figure_id?: string
  kept_figure_id?: string
  code?: string
  /** 服务端固定中文说明（如结构检查未通过的具体原因），不含模型自由文本。 */
  detail?: string
}

export interface AiReviewDisplay {
  status: typeof statuses[number]
  stale_reason?: 'content_changed'
  failure_reason?: AiReviewFailureReason
  items: AiReviewDisplayItem[]
}

function member<T extends string>(values: readonly T[], value: unknown): value is T {
  return typeof value === 'string' && (values as readonly string[]).includes(value)
}

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

const nonempty = (value: unknown): value is string => typeof value === 'string' && !!value.trim()

function validItem(item: unknown): item is AiReviewDisplayItem {
  if (!object(item)) return false
  const { field, issue_type: issue, action, outcome, evidence, figure_id: excluded, kept_figure_id: kept } = item
  if (!member(actions, action) || !member(outcomes, outcome)) return false
  if (field !== undefined && !member(fields, field)) return false
  if (issue !== undefined && !member(issues, issue)) return false
  if (item.code !== undefined && typeof item.code !== 'string') return false
  if (item.detail !== undefined && !nonempty(item.detail)) return false
  if (evidence !== undefined && (!object(evidence) || !nonempty(evidence.observation)
    || !Array.isArray(evidence.image_ids) || !evidence.image_ids.length || !evidence.image_ids.every(nonempty))) return false

  if (outcome === 'applied') {
    if (!field || action === 'none' || !evidence || item.before === undefined || item.after === undefined || item.before === item.after) return false
  } else if ('before' in item || 'after' in item) return false
  if (action === 'exclude_figure') {
    if (field !== 'figures' || issue !== 'figure_duplicate' || !nonempty(excluded) || !nonempty(kept) || excluded === kept) return false
    if (outcome === 'applied') {
      return typeof item.before === 'number' && typeof item.after === 'number' && item.before > item.after && item.after >= 1
        && object(evidence) && Array.isArray(evidence.image_ids)
        && evidence.image_ids.includes(`figure:${excluded}`) && evidence.image_ids.includes(`figure:${kept}`)
    }
    return true
  }
  if (excluded !== undefined || kept !== undefined) return false
  // 旧记录可能只有已保存的字段和值，不从原因补猜错误类型。
  if (!issue || action === 'none') return true
  if (!Object.hasOwn(repairRules, issue)) return false
  const [allowedFields, allowedActions] = repairRules[issue as keyof typeof repairRules]
  return member(allowedFields, field) && member(allowedActions, action)
}

/** 即使前端落后于服务端版本，未识别的审核结论也不能显示成通过。 */
export function isAiReviewDisplay(value: unknown): value is AiReviewDisplay {
  if (!object(value) || !member(statuses, value.status) || !Array.isArray(value.items) || !value.items.every(validItem)) return false
  if (value.stale_reason !== undefined && (value.status !== 'stale' || value.stale_reason !== 'content_changed')) return false
  if (value.failure_reason !== undefined && (value.status !== 'failed' || !member(failureReasons, value.failure_reason))) return false
  if (value.status === 'passed') return value.items.every(item => item.outcome === 'verified')
  if (value.status === 'corrected') return value.items.some(item => item.outcome === 'applied')
    && value.items.every(item => item.outcome === 'applied' || item.outcome === 'verified')
  return true
}
