import type { ImportJobDto } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


const stageLabels: Record<string, string> = {
  preparing_pdf: '标准 PDF',
  mineru: 'MinerU 解析',
  splitting: '规则切题',
  embedding: '向量化',
  deduplicating: '重复判断',
  routing: '审核分流',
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
    stageLabel: dto.stage === 'splitting' && dto.split_strategy === 'llm' ? '大模型切题' : (dto.stage && stageLabels[dto.stage]) || '尚未开始',
    progressLabel: `${Math.round(dto.progress * 100)}%`,
    canCancel: dto.status === 'queued' || dto.status === 'running',
    canRetry: dto.status === 'failed' && !(dto.split_strategy === 'llm' && (dto.stage_states.splitting?.error as { retryable?: boolean } | undefined)?.retryable === false),
  }
}
