import { toErrorView } from '@/lib/view-models/errors'

/** 仅用于本地、可公开的审核校验提示；服务端错误仍走统一脱敏。 */
export class PaperReviewProblem extends Error {}

export function paperReviewError(cause: unknown) {
  return cause instanceof PaperReviewProblem ? cause.message : toErrorView(cause).message
}
