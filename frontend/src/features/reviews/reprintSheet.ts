/** 导入单题核对单的严格边界：旧文件、额外动作、身份矛盾一律拒绝。 */
import type { ReprintSheet, ReviewContextDto, SourceComparisonDto } from '@/lib/api'
import { duplicateTargetProblem, type ReviewFigure } from './FigureComparison'
import { PaperReviewProblem } from './paperReviewErrors'
import { comparisonAgrees, figureSources, sourceJobId } from './sourceReview'

const UUID = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/
const BASE = ['job_id', 'paper_id', 'candidate_id', 'version', 'status', 'bundle_hash', 'content_hash', 'review_hash', 'confirmed']

function onlyKeys(value: unknown, keys: string[]): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key))
}

function text(value: unknown, max: number): value is string {
  return typeof value === 'string' && Boolean(value.trim()) && value.length <= max
}

export function readReprintSheet(raw: string, context: ReviewContextDto, comparison: SourceComparisonDto) {
  const c = context.candidate
  const malformed = new PaperReviewProblem('请选择工具导出的单题 JSON 核对单或恢复单，不能预先确认或混合多项操作。')
  let input: unknown
  try { input = JSON.parse(raw) } catch { throw malformed }
  if ((!onlyKeys(input, [...BASE, 'pairs']) && !onlyKeys(input, [...BASE, 'restore_event_id']))
    || input.confirmed !== false || typeof input.review_hash !== 'string' || !/^[a-f0-9]{64}$/.test(input.review_hash)) throw malformed
  if (!c.bundle_hash || !c.content_hash || context.formal_question || context.relation_id
    || (c.status !== 'approved' && c.status !== 'review_required') || input.status !== c.status
    || input.paper_id !== context.paper.id || input.candidate_id !== c.id || input.version !== c.version
    || comparison.version !== c.version || input.content_hash !== c.content_hash || input.bundle_hash !== c.bundle_hash
    || typeof input.job_id !== 'string' || sourceJobId(comparison) !== input.job_id
    || !comparisonAgrees(comparison, { candidateId: c.id, bundleHash: c.bundle_hash, contentHash: c.content_hash })) {
    throw new PaperReviewProblem('试卷、题目、版本、审核状态或来源不符，请刷新后重新导出本题核对单。')
  }
  const sources = figureSources(c.split_evidence)
  const problem = new PaperReviewProblem('图对与当前原图、归属或已保存的排除关系不符，请重新核对。')
  const figures = (c.figures ?? []).map((f, index): ReviewFigure => {
    const ref = sources.get(f.artifact_id)
    if (!ref) throw problem
    return { key: ref.figureId, artifactId: f.artifact_id, index, path: f.path, role: f.role ?? null, optionLabel: f.option_label ?? null,
      page: ref.page, caption: `题图 ${index + 1}`, duplicateOf: f.duplicate_of ?? null }
  })
  if (new Set(figures.map((f) => f.key)).size !== figures.length) throw problem
  const restore = 'restore_event_id' in input
  if (restore && (typeof input.restore_event_id !== 'string' || !UUID.test(input.restore_event_id))) throw malformed
  // 恢复单只指向审计事件，不声称知道该事件变更了哪些图；预览当前全部排除关系。
  const pairs: unknown = restore ? figures.filter((f) => f.duplicateOf).map((f) => ({
    figure_id: f.key, kept_figure_id: figures.find((x) => x.artifactId === f.duplicateOf)?.key,
    reason: c.figures?.[f.index].duplicate_reason || '未记录原因', visual_evidence: '当前排除关系，仅撤销指定审计事件新增的排除。',
  })) : input.pairs
  if (!Array.isArray(pairs) || !pairs.length || pairs.length > 128) throw malformed
  const preview = pairs.map((pair: unknown) => {
    if (!onlyKeys(pair, ['figure_id', 'kept_figure_id', 'reason', 'visual_evidence'])
      || !text(pair.figure_id, 128) || !text(pair.kept_figure_id, 128)
      || !text(pair.reason, 1000) || !text(pair.visual_evidence, 1000)) throw malformed
    const source = figures.find((f) => f.key === pair.figure_id)
    const kept = figures.find((f) => f.key === pair.kept_figure_id)
    if (!source || !kept || kept.duplicateOf || (!restore && (source.duplicateOf || duplicateTargetProblem(source, kept)
      || figures.some((f) => f.duplicateOf === source.artifactId)))) throw problem
    return { source, kept, reason: pair.reason, evidence: pair.visual_evidence }
  })
  const removed = new Set(preview.map((pair) => pair.source.key))
  if (removed.size !== preview.length || preview.some(({ kept }) => removed.has(kept.key))) throw problem
  // 不透传任意 JSON；请求只由已核对的本题字段重新组装。
  const sheet: ReprintSheet = {
    paper_id: context.paper.id, candidate_id: c.id, version: c.version, status: c.status, job_id: input.job_id,
    bundle_hash: c.bundle_hash, content_hash: c.content_hash, review_hash: input.review_hash, confirmed: false,
    ...(restore && typeof input.restore_event_id === 'string' ? { restore_event_id: input.restore_event_id } : {
      pairs: preview.map(({ source, kept, reason, evidence }) => ({
        figure_id: source.key, kept_figure_id: kept.key, reason, visual_evidence: evidence,
      })),
    }),
  }
  return { sheet, preview }
}
