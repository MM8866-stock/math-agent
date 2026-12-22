// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/imports.ts）。
/**
 * 模块职责：把导入任务 DTO 转成界面视图，集中处理阶段、状态与失败文案。
 */

import type { ImportCompletion, ImportJobDto, JsonObject } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


export const AI_RECOGNITION_STRATEGY = 'primary-with-ai-review-v1'
export const RULE_ASSEMBLY_STRATEGY = 'rule-assembly-ai-review-v1'
export const AI_REVIEW_POLICY = 'ai-exception-review-v1'

/** 只使用明确的新策略快照，不能将历史手动或规则自动审核解释为 AI 审核。 */
export function isAiExceptionReview(value: {
  recognition_strategy?: string | null
  review_policy?: string | null
  review_mode?: string | null
  recognition_evaluation?: boolean
}): boolean {
  return !value.recognition_evaluation
    && (value.recognition_strategy === AI_RECOGNITION_STRATEGY || value.recognition_strategy === RULE_ASSEMBLY_STRATEGY)
    && value.review_policy === AI_REVIEW_POLICY
    && value.review_mode === 'automatic'
}

const stageLabels: Record<string, string> = {
  preparing_pdf: '标准 PDF',
  mineru: 'MinerU 解析',
  splitting: '模型切题',
  embedding: '向量化',
  deduplicating: '重复判断',
  routing: '审核分流',
  locating_questions: '定位题目',
  cropping_questions: '裁剪题目',
  awaiting_region_review: '裁剪校对',
  extracting_questions: '逐题识别',
}

const sourceLabels: Record<string, string> = {
  zjw: '组卷网',
  local_upload: 'PDF 导入',
}

/** 导入列表与详情共用的展示字段：来源、阶段、进度与可执行动作。 */
export interface ImportView {
  id: string
  title: string
  sourceLabel: string
  status: StatusView
  stageLabel: string
  progressLabel: string
  /** 阶段内细分进度，例如逐题识别的 12/56；没有时为空串。 */
  stageDetail: string
  canCancel: boolean
  canRetry: boolean
}

/** 组卷网清单失败任务已重新入队并等待批次依次启动；后端暂保留原任务失败状态。 */
export function isBatchRetryQueued(
  job: Pick<ImportJobDto, 'status' | 'batch_retry_queued'>,
): boolean {
  return job.status === 'failed' && Boolean(job.batch_retry_queued)
}

/** AI 审核作为 embedding 调度前置子阶段失败时，任务 current_stage 仍停在 embedding，但真实卡点在 ai_review。 */
export function isAiReviewStageFailed(
  job: Pick<ImportJobDto, 'stage' | 'stage_states'>,
): boolean {
  return job.stage === 'embedding'
    && job.stage_states?.ai_review?.status === 'failed'
    && job.stage_states?.embedding?.status !== 'running'
    && job.stage_states?.embedding?.status !== 'failed'
}

function aiReviewStageLabel(
  dto: Pick<ImportJobDto, 'recognition_strategy' | 'stage_states'>,
  failed: boolean,
): string {
  if (failed) {
    const error = dto.stage_states?.ai_review?.error
    const phase = error && typeof error === 'object' && !Array.isArray(error)
      ? (error as { phase?: unknown }).phase
      : undefined
    if (phase === 'secondary_review') return '独立二审'
    return dto.recognition_strategy === RULE_ASSEMBLY_STRATEGY ? 'AI 图文一致性审核' : '独立 AI 审核'
  }
  return 'AI 图文一致性审核'
}

/** 把导入任务 DTO 转成视图模型，并按状态推导可取消/可重试。 */
export function toImportView(dto: ImportJobDto): ImportView {
  if (isBatchRetryQueued(dto)) {
    return {
      id: dto.id,
      title: dto.paper_title,
      sourceLabel: sourceLabels[dto.source] || '其他来源',
      status: importStatusView(dto),
      stageLabel: '等待批次调度',
      progressLabel: '排队中',
      stageDetail: retainedRetryProgressLabel(dto) ?? '',
      canCancel: false,
      canRetry: false,
    }
  }
  const manual = dto.workflow?.phase === 'manual_content_required'
  const humanReview = dto.workflow?.phase === 'question_review'
  const reviewing = !manual && !humanReview && isAiExceptionReview(dto) && dto.stage_states.ai_review?.status === 'running'
  const aiReviewFailed = !manual && !humanReview && isAiExceptionReview(dto) && isAiReviewStageFailed(dto)
  const reviewProgress = reviewing ? aiReviewProgress(dto) : null
  return {
    id: dto.id,
    title: dto.paper_title,
    sourceLabel: sourceLabels[dto.source] || '其他来源',
    status: importStatusView(dto),
    stageLabel: manual ? '人工内容补录' : humanReview ? '题目人工审核' : dto.workflow?.phase === 'crop_review' ? '人工裁剪核对' : reviewing ? aiReviewStageLabel(dto, false) : aiReviewFailed ? aiReviewStageLabel(dto, true) : dto.recognition_evaluation && dto.stage === 'extracting_questions'
      ? '双路识别评估'
      : dto.stage === 'extracting_questions' && isAiExceptionReview(dto) && dto.recognition_strategy === RULE_ASSEMBLY_STRATEGY
        ? '规则字段组装'
        : (dto.stage && stageLabels[dto.stage]) || '尚未开始',
    progressLabel: manual ? '待人工补录' : humanReview ? '待人工审核' : reviewing ? reviewProgress ? `${reviewProgress.percent}%` : '审核中' : `${Math.round(dto.progress * 100)}%`,
    stageDetail: manual ? '不会自动识别或批准' : humanReview ? '' : reviewing
      ? reviewProgress ? `已审核 ${reviewProgress.finished}/${reviewProgress.total}` : '正在获取审核进度'
      : aiReviewFailed
        ? (retainedRetryProgressLabel(dto, 'ai_review') ?? '')
      : dto.stage === 'extracting_questions' ? questionProgressLabel(dto) : '',
    canCancel: dto.status === 'queued' || dto.status === 'running' || dto.status === 'awaiting_region_review',
    canRetry: dto.status === 'failed' || dto.status === 'cancelled',
  }
}

/**
 * 逐题识别是整卷里最长的阶段，但 job.progress 在该阶段是固定值，界面会显得停住。
 * 这里读后端已经写进 stage_states 的逐题计数，让进度可观察。
 */
export function questionProgressLabel(job: ImportJobDto): string {
  const state = job.stage_states?.extracting_questions
  if (!state) return ''
  const finished = typeof state.finished_count === 'number' ? state.finished_count : null
  const total = typeof state.question_count === 'number' ? state.question_count : null
  if (finished === null || total === null || total <= 0 || finished < 0) return ''
  return `${Math.min(finished, total)}/${total}`
}

/** AI 审核进度来自服务端已落库的逐题计数，不用整卷固定进度模拟。 */
export function aiReviewProgress(job: ImportJobDto): { finished: number; total: number; percent: number } | null {
  const state = job.stage_states.ai_review
  const finished = state?.finished_count
  const total = state?.question_count
  if (typeof finished !== 'number' || !Number.isSafeInteger(finished) || finished < 0
    || typeof total !== 'number' || !Number.isSafeInteger(total) || total <= 0) return null
  const bounded = Math.min(finished, total)
  return { finished: bounded, total, percent: Math.floor(bounded / total * 100) }
}

function formatRetainedStageProgress(job: ImportJobDto, stageKey: string): string | null {
  if (stageKey !== 'extracting_questions' && stageKey !== 'ai_review') return null
  const state = job.stage_states?.[stageKey]
  const finished = state?.finished_count
  const total = state?.question_count
  if (typeof finished !== 'number' || !Number.isSafeInteger(finished) || finished <= 0
    || typeof total !== 'number' || !Number.isSafeInteger(total) || total <= 0) {
    return null
  }
  const bounded = Math.min(finished, total)
  return stageKey === 'ai_review'
    ? `已保留 ${bounded}/${total} 题审核进度`
    : `已保留 ${bounded}/${total} 题进度`
}

/** 批次排队重试时读取失败阶段保留的已处理题数，供列表、时间线与详情提示共享。 */
export function retainedRetryProgressLabel(job: ImportJobDto, stageKey?: string): string | null {
  if (stageKey !== undefined) return formatRetainedStageProgress(job, stageKey)
  if (job.stage && job.stage_states?.[job.stage]?.status !== 'succeeded') {
    const current = formatRetainedStageProgress(job, job.stage)
    if (current) return current
  }
  for (const key of ['extracting_questions', 'ai_review'] as const) {
    if (job.stage_states?.[key]?.status === 'failed') {
      const retained = formatRetainedStageProgress(job, key)
      if (retained) return retained
    }
  }
  return null
}

/**
 * 保留后端 question_review 门禁事实：历史双门禁等待人工，新策略仅疑问等待人工。
 * 审核定稿前不会写入正式试卷关系，界面须说明仍待处理。
 */
export function questionReviewPending(job: ImportJobDto): boolean {
  if (job.workflow?.phase === 'manual_content_required' || job.workflow?.phase === 'question_review') return true
  if (job.workflow?.phase === 'crop_review' || job.workflow?.phase === 'finalized') return false
  return ['mineru-region-v1', 'zjw-question-llm-v1'].includes(job.pipeline_version ?? '')
    && job.stage_states?.question_review?.status === 'pending'
}

/** 待审核或规则异常转人工时优先展示后端阶段摘要。 */
export function questionReviewLabel(job: ImportJobDto): string | null {
  if (job.workflow?.phase === 'manual_content_required') return '裁片已确认，待人工补录'
  if (job.workflow?.phase === 'question_review') return '待题目人工审核'
  if (!questionReviewPending(job)) return null
  const summary = job.stage_states?.question_review?.summary
  return typeof summary === 'string' && summary.trim() ? summary.trim()
    : isAiExceptionReview(job) ? 'AI 审核发现疑问，待人工处理' : '识别完成，待题目审核'
}

/** 与导入列表服务端筛选保持一致，待题目审核仍属于其他任务。 */
export function importCompletionGroup(job: ImportJobDto): ImportCompletion {
  return job.status === 'succeeded' && !questionReviewPending(job) ? 'completed' : 'other'
}


/** 列表与详情共用：新版等人审时不能显示成「已完成」，否则用户以为已入库。 */
export function importStatusView(job: ImportJobDto): StatusView {
  if (isBatchRetryQueued(job)) return { label: '排队重试中', tone: 'info' }
  if (job.workflow?.phase === 'manual_content_required') return { label: '待人工补录', tone: 'warning' }
  if (job.workflow?.phase === 'question_review') return { label: '待题目人工审核', tone: 'warning' }
  if (job.workflow?.phase === 'crop_review') return { label: '待人工裁剪核对', tone: 'warning' }
  if (job.recognition_evaluation && job.status === 'succeeded') return {
    label: '评估已结束（未入库）', tone: 'neutral',
  }
  if (questionReviewPending(job)) return {
    label: isAiExceptionReview(job) ? '待疑问审核'
      : job.pipeline_version === 'zjw-question-llm-v1' ? '待内容审核' : '待第二次审核', tone: 'warning',
  }
  return toStatusView(job.status)
}
/**
 * 取当前失败阶段的原始错误说明。
 *
 * 说明:
 * 后端把阶段级错误放在 stage_states[stage].error.message；有可读说明时优先展示它，
 * 让运营不打开审计记录也能看到失败原因。
 */
export function stageFailureMessage(job: ImportJobDto): string | null {
  if (!job.stage) return null
  const state = isAiReviewStageFailed(job)
    ? job.stage_states.ai_review
    : job.stage_states[job.stage]
  const error = state?.error
  if (!error || typeof error !== 'object' || Array.isArray(error)) return null
  const message = (error as { message?: unknown }).message
  if (typeof message !== 'string' || !message.trim()) return null
  // 旧任务把上游失败覆盖成调用上限；仅投影已保存的安全分类，不改历史记录或猜测 HTTP 状态。
  const code = (error as { code?: unknown }).code ?? job.error_code
  if (job.status === 'failed' && job.stage === 'locating_questions'
      && code === 'REGION_LAYOUT_BUDGET' && /预算|尝试次数上限/.test(message)) {
    return legacyLocatingFailureMessage(state?.route_history)
  }
  return message
}

function legacyLocatingFailureMessage(history: unknown): string {
  const lastFailure = Array.isArray(history) ? [...history].reverse().find((item: unknown) =>
    item && typeof item === 'object' && !Array.isArray(item) && (item as { status?: unknown }).status === 'failed') : undefined
  const reason = lastFailure && typeof lastFailure === 'object' ? (lastFailure as { reason?: unknown }).reason : null
  const action = '已停止自动调用；请核查后重新处理。'
  // 仅匹配历史版本固定模板，绝不回显任意网关错误正文、URL 或令牌。
  if (typeof reason === 'string') {
    if (/^(?:ProviderHttpStatusError|HTTPStatusError): 定位请求未完成$/.test(reason)) {
      return '定位模型请求失败（旧记录未保存 HTTP 状态码）。请检查模型网关和模型服务状态，确认恢复后重新处理。'
    }
    if (/^(?:TimeoutError|TimeoutException|ReadTimeout|ConnectTimeout|WriteTimeout|PoolTimeout): 定位请求未完成$/.test(reason)) {
      return `定位模型请求超时。请检查模型服务响应和网络连接；${action}`
    }
    if (/^(?:ConnectError|ReadError|WriteError|NetworkError|ProxyError|RemoteProtocolError): 定位请求未完成$/.test(reason)) {
      return `定位模型连接失败。请检查模型网关和网络连接；${action}`
    }
  }
  return `题目定位未完成，旧记录未保存可确认的具体原因。${action}`
}

/** 解析阶段状态里的 ISO 时间戳；缺失或非法返回 null。 */
function parseStageTime(value: unknown): number | null {
  if (typeof value !== 'string' || !value) return null
  const ms = Date.parse(value)
  return Number.isNaN(ms) ? null : ms
}

/** 把毫秒差格式化成「不足1秒」「1.6秒」「45秒」「2分5秒」「1小时2分」这类中文短文本。 */
export function formatDuration(ms: number): string {
  const seconds = Math.max(0, ms / 1000)
  if (seconds < 1) return '不足1秒'
  if (seconds < 10) return `${seconds.toFixed(1)}秒`
  const total = Math.floor(seconds)
  if (total < 60) return `${total}秒`
  const minutes = Math.floor(total / 60)
  const restSeconds = total % 60
  if (minutes < 60) return restSeconds ? `${minutes}分${restSeconds}秒` : `${minutes}分`
  const hours = Math.floor(minutes / 60)
  const restMinutes = minutes % 60
  return restMinutes ? `${hours}小时${restMinutes}分` : `${hours}小时`
}

/**
 * 单个阶段的耗时文案。
 *
 * 说明:
 * 后端把阶段时间写进 stage_states[stage] 的 started_at / finished_at。
 * 已完成阶段直接相减；运行中的阶段用当前时间估算，让「计时」随时间推进。
 * 只有结束时间（去重、人工审核这类没有独立计时的时间点）或缺少时间戳时返回空串，
 * 界面不显示，避免编造耗时。
 */
export function stageDurationLabel(state: JsonObject | undefined, now: number): string {
  const start = parseStageTime(state?.started_at)
  if (start === null) return ''
  const finish = parseStageTime(state?.finished_at)
  if (finish !== null) return finish < start ? '' : formatDuration(finish - start)
  if (state?.status !== 'running' || now < start) return ''
  return formatDuration(now - start)
}

/** 缺少完整计时时展示已有时间点并明示缺失，不用相邻阶段或整卷时间伪造耗时。 */
export function stageTimeLabel(state: JsonObject | undefined, now: number): string {
  const start = parseStageTime(state?.started_at)
  const finish = parseStageTime(state?.finished_at)
  if (start !== null && finish !== null && finish < start) return '耗时记录异常'
  const duration = stageDurationLabel(state, now)
  if (duration) return duration
  const formatTime = (time: number) => new Date(time).toLocaleString('zh-CN', { hour12: false })
  if (finish !== null) return `记录于 ${formatTime(finish)}（耗时未记录）`
  if (start !== null) return `开始于 ${formatTime(start)}（耗时未记录）`
  return state?.status && !['pending', 'queued'].includes(String(state.status)) ? '耗时未记录' : ''
}
