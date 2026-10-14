// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/papers.ts）。
/**
 * 模块职责：把试卷 DTO 转成试卷库列表使用的视图模型。
 */

import type { PaperDto } from '@/lib/api/types'
import { formatLibraryDate, librarySourceLabel } from './library'

const subjectLabels: Record<string, string> = { math: '数学', physics: '物理', chemistry: '化学' }

/** 试卷列表项展示字段，保留详情页使用的来源摘要与版本号。 */
export interface PaperView {
  id: string
  title: string
  sourceProviderLabel: string
  sourceLabel: string | null
  sourceDetail: string
  metadataLabel: string
  createdAtLabel: string
  questionCountLabel: string
  version: number
}

/** 把试卷 DTO 转成视图模型，来源信息按「年份 · 地区 · 类型」拼接。 */
export function toPaperView(dto: PaperDto): PaperView {
  const sourceParts = [
    dto.exam_year == null ? null : `${dto.exam_year}年`,
    dto.region,
    dto.exam_type,
  ].filter((part): part is string => Boolean(part))

  const originalFilename = dto.original_filename?.trim() || dto.source_info?.original_filename?.trim()
  const sourceTitle = dto.source_title?.trim() || dto.source_info?.source_title?.trim()
  const sourceDetail = dto.source_provider === 'local_upload'
    ? originalFilename || sourceTitle
    : sourceTitle || originalFilename
  const metadataParts = [dto.subject ? subjectLabels[dto.subject] || dto.subject : null, dto.grade, ...sourceParts]
    .filter((part): part is string => Boolean(part))

  return {
    id: dto.id,
    title: dto.paper_title,
    sourceProviderLabel: librarySourceLabel(dto.source_provider),
    sourceLabel: sourceParts.length ? sourceParts.join(' · ') : null,
    sourceDetail: sourceDetail || '—',
    metadataLabel: metadataParts.join(' · ') || '—',
    createdAtLabel: formatLibraryDate(dto.created_at),
    questionCountLabel: `${dto.question_count} 道题`,
    version: dto.version,
  }
}
