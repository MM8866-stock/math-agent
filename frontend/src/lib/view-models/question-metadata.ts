// 元数据界面文案；未知状态不当作成功，未知分数不当作零。
import axios from 'axios'
import { toErrorView } from './errors'

export const metadataScopeLabels = {
  hs_required: '高中数学必修',
  hs_required_plus_selective: '高中数学必修与选择性必修',
}
export function metadataRunActive(status?: string): boolean {
  return status === 'queued' || status === 'running'
}
export function metadataStatusLabel(status: string): string {
  return ({ queued: '排队中', running: '分析中', succeeded: '分析完成（仅建议）', failed: '分析失败', cancelled: '已取消', confirmed: '已人工确认', pending: '待人工确认', needs_review: '需要人工复核', skipped: '已跳过', none: '暂无结果', legacy: '历史元数据', suggested: '待人工确认' } as Record<string, string>)[status] ?? '状态未知'
}
export function metadataSourceLabel(source: string): string {
  return ({ model: '模型建议', manual: '人工修订', legacy: '历史元数据' } as Record<string, string>)[source] ?? '其他来源'
}
export function metadataEvidenceLabel(type?: string | null): string {
  return type === 'source' ? '来源证据' : type === 'derived' ? '模型推导（非原文事实）' : '证据类型未提供'
}
export function metadataRoleLabel(role: string): string {
  return ({ core: '核心知识', tool: '工具知识', auxiliary: '辅助知识' } as Record<string, string>)[role] ?? '其他角色'
}
export function metadataDecisionLabel(action: string): string {
  return ({ confirm: '确认', replace: '修正', skip: '跳过' } as Record<string, string>)[action] ?? '其他决策'
}
const failureLabels: Record<string, string> = {
  METADATA_CONFIG_DISABLED: '元数据分析功能尚未开启，请联系管理员。',
  METADATA_CATALOG_UNAVAILABLE: '高中数学目录尚未发布，请联系管理员初始化并发布目录。',
  METADATA_MODEL_UNAVAILABLE: '元数据模型未配置或不可用，请管理员在模型设置中启用分析与复核用途，并检查图片能力。',
  METADATA_SCOPE_UNSUPPORTED: '该题不属于支持的高中数学范围，请核对题目与课程范围。',
  METADATA_RESULT_STALE: '题目内容已变化，旧分析结果已过期，请重新分析。',
  METADATA_RUN_NOT_CANCELLABLE: '任务已结束，无法取消，请刷新状态。',
  metadata_images_unsupported: '模型缺少图片能力，请管理员配置支持图片的分析与复核模型。',
}
export function metadataFailureLabel(code?: string | null): string | null {
  return code ? failureLabels[code] ?? null : null
}
export function metadataErrorMessage(error: unknown): string {
  if (axios.isAxiosError<{ error?: { code?: string }; detail?: { code?: string }; code?: string }>(error)) {
    const code = error.response?.data?.error?.code ?? error.response?.data?.detail?.code ?? error.response?.data?.code
    const message = metadataFailureLabel(code)
    if (message) return message
  }
  return toErrorView(error).message
}

/** 历史 evidence 是开放 JSON；仅提取可展示的步骤字段，不输出模型快照。 */
export function metadataEvidenceSteps(evidence: unknown): Array<{ id: string; action: string; type: string | null }> {
  if (!evidence || typeof evidence !== 'object' || !('steps' in evidence) || !Array.isArray(evidence.steps)) return []
  return evidence.steps.flatMap((step: unknown) => {
    if (!step || typeof step !== 'object' || !('id' in step) || typeof step.id !== 'string' || !('action' in step) || typeof step.action !== 'string') return []
    return [{ id: step.id, action: step.action, type: 'evidence_type' in step && typeof step.evidence_type === 'string' ? step.evidence_type : null }]
  })
}

/** 运行证据也可能来自旧版解答，缺少目录名称时保留原有标识。 */
export function metadataTagNames(evidence: unknown, key: 'methods' | 'pitfalls' | 'unmapped_concepts'): string[] {
  if (!evidence || typeof evidence !== 'object') return []
  const items = (evidence as Record<string, unknown>)[key]
  if (!Array.isArray(items)) return []
  return items.flatMap((item: unknown) => {
    if (!item || typeof item !== 'object') return []
    const name = 'name' in item && typeof item.name === 'string' ? item.name.trim() : ''
    const id = 'stable_id' in item && typeof item.stable_id === 'string' ? item.stable_id : ''
    const sub = 'sub_question' in item && typeof item.sub_question === 'string' ? item.sub_question : ''
    return name || id ? [`${name || id}${sub ? `（小问 ${sub}）` : ''}`] : []
  })
}

export const MATRIX_V2_SCHEME = 'matrix_v2'
export const MATRIX_V2_DIMENSION_KEYS = ['knowledge', 'computation', 'thinking'] as const
const MATRIX_V2_DIMENSION_KEY_SET = new Set<string>(MATRIX_V2_DIMENSION_KEYS)

export function isMatrixV2Dimensions(rows?: ReadonlyArray<{ key: string }> | null): boolean {
  if (!rows || rows.length !== MATRIX_V2_DIMENSION_KEYS.length) return false
  const keys = new Set(rows.map((row) => row.key))
  return keys.size === MATRIX_V2_DIMENSION_KEYS.length && rows.every((row) => MATRIX_V2_DIMENSION_KEY_SET.has(row.key))
}

export function isMatrixV2Scheme(
  scheme?: string | null,
  rows?: ReadonlyArray<{ key: string }> | null,
): boolean {
  if (scheme === MATRIX_V2_SCHEME) return !rows?.length || isMatrixV2Dimensions(rows)
  if (scheme != null && scheme !== '') return false
  return isMatrixV2Dimensions(rows)
}

export function metadataDifficultyTierLabel(label?: string | null): string {
  const text = label?.trim()
  return text ? text : '待定'
}

export function metadataDifficultySummary(
  result: {
    difficulty_scheme?: string | null
    difficulty_label?: string | null
  },
  rows?: ReadonlyArray<{ key: string }> | null,
): string {
  if (isMatrixV2Scheme(result.difficulty_scheme, rows)) {
    return `难度档位（未校准）：${metadataDifficultyTierLabel(result.difficulty_label)}`
  }
  return '暂无三维评估'
}
