// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/questions.ts）。

import type { QuestionDto } from '@/lib/api/types'
import { questionPreview } from './question-preview'
import { toStatusView, type StatusView } from './status'


const typeLabels: Record<string, string> = {
  choice: '选择题',
  fill_blank: '填空题',
  subjective: '解答题',
  proof: '证明题',
  unknown: '题型待确认',
}

export interface QuestionView {
  id: string
  title: '题目详情'
  numberLabel: string
  typeLabel: string
  stem: string
  stemPreview: string
  status: StatusView
  paperCountLabel: string
  difficultyLabel: string | null
  version: number
}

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
    difficultyLabel: dto.difficulty_label,
    version: dto.version,
  }
}
