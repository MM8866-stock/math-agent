// 模块职责：前端共享 API、状态与视图逻辑（frontend/src/lib/view-models/candidates.ts）。
/**
 * 模块职责：把审核候选项 DTO 转成界面使用的视图模型。
 */

import type { ReviewItemDto } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


/** 候选项列表/详情共用的展示字段，后端枚举已翻成中文。 */
export interface CandidateView {
  id: string
  routeLabel: string
  status: StatusView
  paperTitle: string
  questionNumberText: string | null
  stem: string
  version: number
}

/** 把候选项 DTO 转成视图模型：审核路线与题号已本地化。 */
export function toCandidateView(dto: ReviewItemDto): CandidateView {
  return {
    id: dto.id,
    routeLabel: dto.review_route === 'provisional' ? '建议复核' : '必须审核',
    status: toStatusView(
      dto.review_route === 'provisional' ? 'provisional' : 'review_required',
    ),
    paperTitle: dto.paper_title,
    questionNumberText: dto.question_no ? `原卷题号 ${dto.question_no}` : null,
    stem: dto.stem_text,
    version: dto.version,
  }
}
