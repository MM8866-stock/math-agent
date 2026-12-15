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
  gradeLabel: string | null
  yearLabel: string | null
  regionLabel: string | null
  schoolLabel: string | null
  examTypeLabel: string | null
  createdAtLabel: string
  createdDateLabel: string
  questionCountLabel: string
  questionCount: number
  version: number
}

/** 把试卷 DTO 转成视图模型，同时输出组卷网卡片所需的标签切片。 */
export function toPaperView(dto: PaperDto): PaperView {
  const yearLabel = dto.exam_year == null ? null : `${dto.exam_year}年`
  const gradeLabel = dto.grade ? `${dto.grade}${dto.semester || ''}` : null
  const regionLabel = dto.region || null
  const schoolLabel = dto.school || null
  const examTypeLabel = dto.exam_type || null
  const sourceParts = [yearLabel, regionLabel, schoolLabel, examTypeLabel].filter((part): part is string => Boolean(part))

  const originalFilename = dto.original_filename?.trim() || dto.source_info?.original_filename?.trim()
  const sourceTitle = dto.source_title?.trim() || dto.source_info?.source_title?.trim()
  const sourceDetail = dto.source_provider === 'local_upload'
    ? originalFilename || sourceTitle
    : sourceTitle || originalFilename
  const metadataParts = [dto.subject ? subjectLabels[dto.subject] || dto.subject : null, gradeLabel, ...sourceParts]
    .filter((part): part is string => Boolean(part))
  const createdAtLabel = formatLibraryDate(dto.created_at)

  return {
    id: dto.id,
    title: dto.paper_title,
    sourceProviderLabel: librarySourceLabel(dto.source_provider),
    sourceLabel: sourceParts.length ? sourceParts.join(' · ') : null,
    sourceDetail: sourceDetail || '—',
    metadataLabel: metadataParts.join(' · ') || '—',
    gradeLabel,
    yearLabel,
    regionLabel,
    schoolLabel,
    examTypeLabel,
    createdAtLabel,
    createdDateLabel: createdAtLabel.slice(0, 10),
    questionCountLabel: `${dto.question_count} 道题`,
    questionCount: dto.question_count,
    version: dto.version,
  }
}
