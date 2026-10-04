// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/imports.ts）。
/**
 * 模块职责：把导入任务 DTO 转成界面视图，集中处理阶段、状态与失败文案。
 */

import type { ImportJobDto } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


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
  local_upload: '本地文件',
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

/** 把导入任务 DTO 转成视图模型，并按状态推导可取消/可重试。 */
export function toImportView(dto: ImportJobDto): ImportView {
  return {
    id: dto.id,
    title: dto.paper_title,
    sourceLabel: sourceLabels[dto.source] || '其他来源',
    status: toStatusView(dto.status),
    stageLabel: (dto.stage && stageLabels[dto.stage]) || '尚未开始',
    progressLabel: `${Math.round(dto.progress * 100)}%`,
    stageDetail: questionProgressLabel(dto),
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

/**
 * 新版双门禁流程自动跑完后停在第二次人工审核；在审核定稿前不会写入正式试卷关系，
 * 因此这套试卷此时还不会出现在试卷库，界面要说清楚去哪儿接着做。
 */
export function questionReviewPending(job: ImportJobDto): boolean {
  return ['mineru-region-v1', 'zjw-question-llm-v1'].includes(job.pipeline_version ?? '')
    && job.stage_states?.question_review?.status === 'pending'
}

/** 待审核或规则异常转人工时优先展示后端阶段摘要。 */
export function questionReviewLabel(job: ImportJobDto): string | null {
  if (!questionReviewPending(job)) return null
  const summary = job.stage_states?.question_review?.summary
  return typeof summary === 'string' && summary.trim() ? summary.trim() : '识别完成，待题目审核'
}


/** 列表与详情共用：新版等人审时不能显示成「已完成」，否则用户以为已入库。 */
export function importStatusView(job: ImportJobDto): StatusView {
  if (questionReviewPending(job)) return {
    label: job.pipeline_version === 'zjw-question-llm-v1' ? '待内容审核' : '待第二次审核', tone: 'warning',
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
  const state = job.stage_states[job.stage]
  const error = state?.error
  if (!error || typeof error !== 'object' || Array.isArray(error)) return null
  const message = (error as { message?: unknown }).message
  return typeof message === 'string' && message.trim() ? message : null
}
