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

export interface ImportView {
  id: string
  title: string
  sourceLabel: string
  status: StatusView
  stageLabel: string
  progressLabel: string
  canCancel: boolean
  canRetry: boolean
}

export function toImportView(dto: ImportJobDto): ImportView {
  return {
    id: dto.id,
    title: dto.paper_title,
    sourceLabel: sourceLabels[dto.source] || '其他来源',
    status: toStatusView(dto.status),
    stageLabel: (dto.stage && stageLabels[dto.stage]) || '尚未开始',
    progressLabel: `${Math.round(dto.progress * 100)}%`,
    canCancel: dto.status === 'queued' || dto.status === 'running' || dto.status === 'awaiting_region_review',
    canRetry: dto.status === 'failed' || dto.status === 'cancelled',
  }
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
