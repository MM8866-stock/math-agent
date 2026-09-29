// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/papers.ts）。

import type { PaperDto } from '@/lib/api/types'


const sourceLabels: Record<string, string> = {
  zjw: '组卷网',
  local_upload: '本地文件',
}

export interface PaperView {
  id: string
  title: string
  sourceProviderLabel: string
  sourceLabel: string | null
  questionCountLabel: string
  version: number
}

export function toPaperView(dto: PaperDto): PaperView {
  const sourceParts = [
    dto.exam_year === null ? null : `${dto.exam_year}年`,
    dto.region,
    dto.exam_type,
  ].filter((part): part is string => Boolean(part))

  return {
    id: dto.id,
    title: dto.paper_title,
    sourceProviderLabel: sourceLabels[dto.source_provider] || '其他来源',
    sourceLabel: sourceParts.length ? sourceParts.join(' · ') : null,
    questionCountLabel: `${dto.question_count} 道题`,
    version: dto.version,
  }
}
