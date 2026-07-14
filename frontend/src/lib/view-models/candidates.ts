import type { ReviewItemDto } from '@/lib/api/types'
import { toStatusView, type StatusView } from './status'


export interface CandidateView {
  id: string
  routeLabel: string
  status: StatusView
  paperTitle: string
  questionNumberText: string | null
  stem: string
  version: number
}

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
