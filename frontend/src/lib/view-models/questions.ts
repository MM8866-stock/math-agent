// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/questions.ts）。
/**
 * 模块职责：把题目 DTO 转成题目库与详情页使用的视图模型。
 */

import type { QuestionDto } from '@/lib/api/types'
import { formatLibraryDate, librarySourceLabel } from './library'
import { questionPreview } from './question-preview'
import { toStatusView, type StatusView } from './status'


const typeLabels: Record<string, string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
  unknown: '题型待确认',
}

/** 把后端题型枚举映射为中文名称。 */
export function questionTypeLabel(questionType: string): string {
  return typeLabels[questionType] || questionType || '题型待确认'
}

export interface QuestionSourceView {
  paperId: string
  paperTitle: string
  providerLabel: string
  examYear: number | null
  region: string | null
  school: string | null
  grade: string | null
  semester: string | null
  examType: string | null
}

/** 题目展示字段：题号、题型、题干、来源与入库时间。 */
export interface QuestionView {
  id: string
  title: '题目详情'
  numberLabel: string
  typeLabel: string
  stem: string
  stemPreview: string
  status: StatusView
  paperCountLabel: string
  sources: QuestionSourceView[]
  sourceFallback: string
  createdAtLabel: string
  difficultyLabel: string | null
  version: number
}

/** 把题目 DTO 转成视图模型；题干摘要给列表用，完整题干留给详情页。 */
export function toQuestionView(dto: QuestionDto): QuestionView {
  return {
    id: dto.id,
    title: '题目详情',
    numberLabel: `题目编号 ${dto.question_number}`,
    typeLabel: typeLabels[dto.question_type] || '题型待确认',
    stem: dto.stem_text,
    stemPreview: questionPreview(dto.stem_text),
    status: toStatusView(dto.quality_status),
    paperCountLabel: `${dto.paper_count} 张试卷引用`,
    sources: (dto.sources ?? []).map((source) => ({
      paperId: source.paper_id,
      paperTitle: source.paper_title?.trim() || '—',
      providerLabel: librarySourceLabel(source.source_provider),
      examYear: source.exam_year ?? null,
      region: source.region ?? null,
      school: source.school ?? null,
      grade: source.grade ?? null,
      semester: source.semester ?? null,
      examType: source.exam_type ?? null,
    })),
    sourceFallback: dto.paper_count > 0 ? '来源信息暂缺' : '暂无来源',
    createdAtLabel: formatLibraryDate(dto.created_at),
    difficultyLabel: dto.difficulty_label,
    version: dto.version,
  }
}
