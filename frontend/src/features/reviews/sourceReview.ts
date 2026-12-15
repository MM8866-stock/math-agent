// 模块职责：前端业务功能模块（frontend/src/features/reviews/sourceReview.ts）。
/**
 * 模块职责：来源材料对照的判定与加载工具（哈希、审核模式、几何换算与图片解码校验）。
 */

import { isAxiosError } from 'axios'
import type { CandidateDto, QuestionFigureDto, SourceComparisonDto, SourceComparisonPartDto, SourceFigureAssetDto } from '@/lib/api'
import { api, getCandidateFigure, getCandidateSourceFigure, getCandidateSourcePart, getCandidateSourcePdf, getImportPagePreview, getSourceComparison } from '@/lib/api'
import { reviewProblemLabel, toErrorView } from '@/lib/view-models/errors'
import { cachedSourceBlob, clearSourceMaterialCache, sourceMaterialCacheGeneration } from './sourceMaterialCache'

const HASH_RE = /^[0-9a-f]{64}$/
const PAGE_PREVIEW_RE = /^\/api\/v1\/imports\/([^/]{1,80})\/pages\/([1-9]\d*)\/preview$/
/** 规范 UUID（8-4-4-12 小写十六进制），用于校验退回裁剪的 job_id，避免路径穿越。 */
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const CANDIDATE_FIGURE_RE = /^\/api\/v1\/question-candidates\/([^/]{1,80})\/figures\/([^/]{1,80})$/
const CONFIRMED_FIGURE_RE = /^\/api\/v1\/imports\/([^/]{1,80})\/question-source-bundles\/([^/]{1,80})\/figures\/([^/]{1,80})$/
const SOURCE_FIGURE_RE = /^\/api\/v1\/question-candidates\/([a-zA-Z0-9_-]{1,80})\/source-materials\/figures\/([a-zA-Z0-9_-]{1,80})$/

/** 来源审核模式：旧候选、已确认材料或材料不完整。 */
export type SourceReviewMode = 'legacy' | 'confirmed' | 'incomplete'

/** 确认材料的两个哈希：材料包哈希与内容哈希。 */
export interface ConfirmedSourceHashes {
  bundleHash: string
  contentHash: string
}

/** 人工来源或明确识别失败的受控草稿；标记不随正文补录消失。 */
export function manualSourceCandidate(candidate: Pick<CandidateDto, 'split_evidence'>): boolean {
  const evidence = candidate.split_evidence
  const failure = evidence?.recognition_failure
  return evidence?.source_type === 'pdf_manual' || (
    evidence?.pipeline_version === 'zjw-question-llm-v1'
    && typeof failure === 'object' && failure !== null && 'schema' in failure
    && failure.schema === 'zjw-question-response-v1'
  )
}

/** 识别失败时只有可信资产身份，不替人判断题干图/解析图。 */
export function manualFigureRolesPending(candidate: Pick<CandidateDto, 'split_evidence'>, figures: readonly QuestionFigureDto[]): boolean {
  return candidate.split_evidence?.source_type === 'zjw_question' && manualSourceCandidate(candidate)
    && figures.some((figure) => !figure.duplicate_of && figure.excluded !== true && figure.role !== 'stem' && figure.role !== 'solution')
}

/** 判断当前候选题是否具备单题视觉重解析入口（直接以后端契约字段为准）。 */
export function canReparseCandidate(candidate: Pick<CandidateDto, 'can_reparse'>): boolean {
  return candidate.can_reparse === true
}

/** 判断来源审核模式：两个哈希都缺为旧版，都合法为已确认，其余为不完整。 */
export function sourceReviewMode(candidate: Pick<CandidateDto, 'bundle_hash' | 'content_hash'>): SourceReviewMode {
  const bundle = candidate.bundle_hash
  const content = candidate.content_hash
  const bundlePresent = typeof bundle === 'string' && bundle.length > 0
  const contentPresent = typeof content === 'string' && content.length > 0
  if (!bundlePresent && !contentPresent) return 'legacy'
  if (bundlePresent && contentPresent && HASH_RE.test(bundle) && HASH_RE.test(content)) return 'confirmed'
  return 'incomplete'
}

/** 取确认材料的两个哈希；材料不完整时返回 null。 */
export function confirmedSourceHashes(
  candidate: Pick<CandidateDto, 'bundle_hash' | 'content_hash'>,
): ConfirmedSourceHashes | null {
  if (sourceReviewMode(candidate) !== 'confirmed') return null
  return { bundleHash: candidate.bundle_hash ?? '', contentHash: candidate.content_hash ?? '' }
}

/** 取哈希的前 12 位，用于界面上的短标识。 */
export function shortHash(value: string): string {
  return value.slice(0, 12)
}

/** 把来源片段角色翻成中文；未知角色带上原值。 */
export function roleLabel(role: string | null): string {
  if (role === 'question') return '题面'
  if (role === 'continuation') return '续页'
  if (role === 'answer') return '答案'
  if (role === 'solution') return '解析'
  if (role === 'answer_solution') return '答案解析合并原图'
  if (role === 'figure') return '配图'
  if (role === 'material' || role === 'shared') return '共享材料'
  if (!role) return '角色未知'
  return `角色未知（${role}）`
}

/** 把来源字段名翻成中文；未登记字段原样返回。 */
export function fieldLabel(field: string): string {
  if (field === 'stem_markdown' || field === 'stem') return '题干'
  if (field === 'options') return '选项'
  if (field === 'answer') return '答案'
  if (field === 'solution') return '解析'
  if (field === 'formulas') return '公式'
  return field
}

/** 把来源取得状态翻成中文；未登记状态带上原值。 */
export function sourceStateLabel(state: string | null | undefined): string {
  if (state === 'source_absent') return '原卷没有'
  if (state === 'not_selected') return '未纳入'
  if (state === 'selected' || state === 'linked' || state === 'obtained') return '已取得来源'
  if (state === 'not_obtained') return '尚未取得'
  if (state === 'unknown' || state === 'unresolved') return '待核对'
  if (!state) return '未知'
  return `未知（${state}）`
}

/** 从原页预览路径里解析任务 id 与页码；不匹配时返回 null。 */
export function parseOriginalPage(path: string | undefined): { jobId: string; page: number } | null {
  if (!path) return null
  const match = PAGE_PREVIEW_RE.exec(path)
  if (!match) return null
  const jobId = match[1]
  const page = Number(match[2])
  if (!jobId || !Number.isInteger(page)) return null
  return { jobId, page }
}

/** 这道候选所属的裁剪任务 id；读取后端契约字段 job_id 并校验为规范 UUID，同时核对已提供的原页预览路径不指向其他任务。 */
export function sourceJobId(comparison: Pick<SourceComparisonDto, 'job_id' | 'parts'>): string | null {
  const jobId = comparison.job_id
  if (typeof jobId !== 'string' || !UUID_RE.test(jobId)) return null
  for (const part of comparison.parts) {
    const path: string | null | undefined = part.page_preview_path
    if (path === undefined || path === null) continue
    const located = parseOriginalPage(path)
    if (!located || located.jobId !== jobId) return null
  }
  return jobId
}

/** 校验对照数据是否属于当前候选：候选 ID、两个哈希与区域修订号都要一致。 */
export function comparisonAgrees(
  comparison: Pick<SourceComparisonDto, 'candidate_id' | 'bundle_hash' | 'content_hash' | 'region_revision' | 'bound_region_revision'>,
  expected: { candidateId: string; bundleHash: string; contentHash: string },
): boolean {
  if (comparison.candidate_id !== expected.candidateId) return false
  if (comparison.bundle_hash !== expected.bundleHash || comparison.content_hash !== expected.contentHash) return false
  if (!HASH_RE.test(comparison.bundle_hash) || !HASH_RE.test(comparison.content_hash)) return false
  if (
    typeof comparison.region_revision === 'number'
    && typeof comparison.bound_region_revision === 'number'
    && comparison.region_revision !== comparison.bound_region_revision
  ) {
    return false
  }
  return true
}

/**
 * 材料描述签名：只覆盖决定「要下载哪些对象 URL、材料是否就绪」的字段，不含内容摘要与版本。
 *
 * 保存正文只改动候选项正文和内容摘要，确认材料的片段、配图与修订号不变；
 * 此时签名一致，可以复用已下载的 PDF / 片段 / 原页 / 配图对象 URL。
 * 片段或配图本身变化（材料包变化）时签名不同，调用方必须整包重载。
 */
export function materialSignature(comparison: SourceComparisonDto): string {
  return JSON.stringify({
    source_type: comparison.source_type ?? null,
    bundle_hash: comparison.bundle_hash,
    region_revision: comparison.region_revision ?? null,
    bound_region_revision: comparison.bound_region_revision ?? null,
    crop_pdf_path: comparison.crop_pdf_path ?? null,
    crop_pdf_sha256: comparison.crop_pdf_sha256 ?? null,
    parts: comparison.parts.map((part) => [
      part.part_id,
      part.role ?? null,
      part.page_no ?? null,
      part.rect ?? null,
      part.image_sha256 ?? null,
      part.image_path ?? null,
      part.page_preview_path ?? null,
    ]),
    figures: comparison.figure_assets.map((figure) => [
      figure.figure_id ?? null,
      figure.source_part_id ?? null,
      figure.artifact_id ?? null,
      figure.sha256 ?? null,
      figure.path ?? null,
    ]),
  })
}

/** 材料校验使用原始代号；展示时兼容带 code 的来源问题对象。 */
export function evidenceProblems(value: unknown, format: 'codes' | 'labels' = 'codes'): string[] {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return []
  const problems = (value as { problems?: unknown }).problems
  if (!Array.isArray(problems)) return []
  return problems.flatMap((item) => {
    const code = format === 'labels' && item && typeof item === 'object' ? item.code : item
    if (typeof code !== 'string' || !code.trim()) return []
    return [format === 'labels' ? reviewProblemLabel(code.trim()) : code]
  })
}

/** 把片段矩形规范化为 [x0,y0,x1,y1]；越界或非法时返回 null。 */
export function partRect(part: Pick<SourceComparisonPartDto, 'rect'>): [number, number, number, number] | null {
  const rect = part.rect
  if (!Array.isArray(rect) || rect.length !== 4) return null
  const numbers = rect.map((item) => (typeof item === 'number' && Number.isFinite(item) ? item : Number.NaN))
  if (numbers.some((item) => Number.isNaN(item) || item < 0 || item > 1000)) return null
  const [x0, y0, x1, y1] = numbers
  if (x0 === undefined || y0 === undefined || x1 === undefined || y1 === undefined) return null
  if (x1 <= x0 || y1 <= y0) return null
  return [roundUnit(x0), roundUnit(y0), roundUnit(x1), roundUnit(y1)]
}

/** 判断 inner 矩形是否完整落在 outer 内（且面积为正）。 */
export function rectWithinPart(
  outer: readonly [number, number, number, number],
  inner: readonly [number, number, number, number],
): boolean {
  return inner[0] >= outer[0] && inner[1] >= outer[1] && inner[2] <= outer[2] && inner[3] <= outer[3]
    && inner[2] > inner[0] && inner[3] > inner[1]
}

/** 把片段内的百分比图框换算成页面坐标；越出片段范围时返回 null。 */
export function pageRectFromImageBox(
  part: readonly [number, number, number, number],
  box: { x: number; y: number; width: number; height: number },
): [number, number, number, number] | null {
  if (box.width <= 0 || box.height <= 0) return null
  const [x0, y0, x1, y1] = part
  const left = x0 + (box.x / 100) * (x1 - x0)
  const top = y0 + (box.y / 100) * (y1 - y0)
  const right = x0 + ((box.x + box.width) / 100) * (x1 - x0)
  const bottom = y0 + ((box.y + box.height) / 100) * (y1 - y0)
  const rect: [number, number, number, number] = [roundUnit(left), roundUnit(top), roundUnit(right), roundUnit(bottom)]
  return rectWithinPart(part, rect) ? rect : null
}

function roundUnit(value: number): number {
  return Math.round(Math.min(1000, Math.max(0, value)) * 100) / 100
}

/** 审核令牌：按来源模式给出的可比较标识（旧版、不完整或已确认哈希）。 */
export type ReviewTokens =
  | { kind: 'legacy' }
  | { kind: 'incomplete' }
  | { kind: 'confirmed'; bundleHash: string; contentHash: string }

/** 按候选的哈希情况生成审核令牌，供对照与提交使用。 */
export function reviewTokens(candidate: Pick<CandidateDto, 'bundle_hash' | 'content_hash'>): ReviewTokens {
  const mode = sourceReviewMode(candidate)
  if (mode === 'legacy') return { kind: 'legacy' }
  if (mode !== 'confirmed') return { kind: 'incomplete' }
  const hashes = confirmedSourceHashes(candidate)
  if (!hashes) return { kind: 'incomplete' }
  return { kind: 'confirmed', bundleHash: hashes.bundleHash, contentHash: hashes.contentHash }
}

/** 判断错误详情里是否标记了「需要退回裁剪」。 */
export function reopenCropRequested(details: unknown): boolean {
  return typeof details === 'object' && details !== null && !Array.isArray(details)
    && (details as { reopen_crop?: unknown }).reopen_crop === true
}

/**
 * 退回裁剪失败的原因文案。
 *
 * 第二次审核只有这里能解释能不能退回：后端用一句可执行的服务端原因说明拒绝
 * （例如已正式发布或已有正式关联），通用文案会把它吞成「内容不符合要求」，
 * 用户就不知道下一步该做什么。
 *
 * 参数:
 * cause: reopen 请求抛出的错误。
 *
 * 返回:
 * 服务端原因（可读到时）或通用说明，附带显式重新处理的做法。
 */
export function reopenCropFailure(cause: unknown): string {
  const reason = serverReason(cause) ?? toErrorView(cause).message
  const sentence = /[。！？!?]$/.test(reason) ? reason : `${reason}。`
  return `退回裁剪失败：${sentence}这里不会自动重跑 MinerU 或自动重新识别，请在导入中心对这道题所属的任务显式重新处理。`
}

/** 只读后端错误体里那句给用户看的原因；读不到就交给调用方回落。 */
function serverReason(cause: unknown): string | null {
  const data: unknown = isAxiosError(cause) ? cause.response?.data : null
  if (typeof data !== 'object' || data === null) return null
  const error = (data as { error?: unknown }).error
  if (typeof error !== 'object' || error === null) return null
  const message = (error as { message?: unknown }).message
  return typeof message === 'string' && message.trim() ? message.trim() : null
}


/** 单个已加载的配图资产。 */
export interface LoadedFigureAsset {
  asset: SourceFigureAssetDto
  /** 确认包配图 → confirmed；候选当前 figures/figure_refs 里的补图 → candidate。 */
  origin: 'confirmed' | 'candidate'
}

/** 一次加载得到的来源材料集合。 */
export interface LoadedSourceMaterials {
  comparison: SourceComparisonDto
  pdfUrl: string | null
  partUrls: Record<string, string>
  pageUrls: Record<number, string>
  figureUrls: Record<string, string>
  figureAssets: LoadedFigureAsset[]
  issues: string[]
}

/** 首张片段已由 Image.decode 确认可显示；其余材料仍在加载，不构成审核就绪。 */
export interface SourceMaterialsPreview {
  comparison: SourceComparisonDto
  partUrls: Record<string, string>
}

/** 来源材料加载结果：成功时给出材料集合，失败时给出原因。 */
export type SourceMaterialsResult =
  | { kind: 'ok'; bundle: LoadedSourceMaterials }
  | { kind: 'failed'; message: string }

/** 配图加载目标：候选补图、来源材料配图或确认包配图。 */
export type FigureLoadTarget =
  | { kind: 'candidate'; candidateId: string; artifactId: string }
  | { kind: 'source'; candidateId: string; figureId: string }
  | { kind: 'confirmed'; jobId: string; questionKey: string; figureId: string }

/** 配图资产的稳定键：优先 artifact_id，其次 figure_id，都没有时用 missing。 */
export function figureAssetKey(figure: Pick<SourceFigureAssetDto, 'artifact_id' | 'figure_id'>): string {
  return figure.artifact_id || figure.figure_id || 'missing'
}

/**
 * 候选当前的补图资产来源。
 *
 * 确认包（source-comparison.figure_assets）是对外冻结的，补图成功后的资产不在里面，
 * 只在候选当前数据：figures 多一条，split_evidence.figure_refs 也会补上 artifact_id 和 path。
 */
export interface CandidateFigureSource {
  /** 候选 DTO 的 figures。 */
  figures?: unknown
  /** 候选的 split_evidence，用来读取 figure_refs。 */
  evidence?: unknown
}

/**
 * 把候选当前数据里的补图资产归一成和确认包配图一样的描述。
 *
 * 参数:
 * source: 候选的 figures 和 split_evidence；缺省表示没有补图。
 *
 * 返回:
 * 归一化后的配图资产；同一个 artifact_id（或同一条路径）只保留一条。
 */
export function candidateFigureAssets(source?: CandidateFigureSource | null): SourceFigureAssetDto[] {
  const assets: SourceFigureAssetDto[] = []
  const seen = new Set<string>()
  const add = (asset: SourceFigureAssetDto) => {
    const key = asset.artifact_id || asset.path
    if (!key || seen.has(key)) return
    seen.add(key)
    assets.push(asset)
  }
  for (const figure of recordsOf(source?.figures)) {
    const path = textOf(figure.path)
    const artifactId = textOf(figure.artifact_id)
    if (!path && !artifactId) continue
    add({ figure_id: null, source_part_id: null, artifact_id: artifactId, sha256: null, path })
  }
  for (const ref of recordsOf(recordOf(source?.evidence)?.figure_refs)) {
    const path = textOf(ref.path)
    const artifactId = textOf(ref.artifact_id)
    if (!path && !artifactId) continue
    add({
      figure_id: textOf(ref.figure_id),
      source_part_id: textOf(ref.source_part_id),
      artifact_id: artifactId,
      sha256: null,
      path,
    })
  }
  return assets
}

/** 重复键不可用于判定来源；不把后出现的记录当作对旧身份的覆盖。 */
function uniqueSourceRecords(rows: Record<string, unknown>[], key: string) {
  const index = new Map<string, Record<string, unknown> | null>()
  for (const row of rows) {
    const id = textOf(row[key])
    if (id) index.set(id, index.has(id) ? null : row)
  }
  return index
}

/** 只展示能从同一候选的唯一原始配图引用和来源片段核实的页码。 */
export function figureSources(evidence: CandidateDto['split_evidence']) {
  const sources = new Map<string, { page: number; figureId: string; partId: string }>()
  const parts = uniqueSourceRecords(recordsOf(evidence?.part_refs), 'part_id')
  const refs = recordsOf(evidence?.figure_refs)
  const figures = uniqueSourceRecords(refs, 'figure_id')
  for (const [id, ref] of uniqueSourceRecords(refs, 'artifact_id')) {
    const figureId = textOf(ref?.figure_id)
    const partId = textOf(ref?.source_part_id)
    if (!partId || !figureId || figures.get(figureId) !== ref) continue
    const page = parts.get(partId)?.page_no
    if (typeof page === 'number' && Number.isInteger(page) && page > 0) sources.set(id, { page, figureId, partId })
  }
  return sources
}

/** 上游疑点仅作为定位线索。来源片段或图号不一致时最多展示页码，不自动推断对应图。 */
export function pendingFigureHints(candidate: CandidateDto, sources: ReturnType<typeof figureSources>) {
  const evidence = candidate.split_evidence
  const verification = candidate.ai_review?.post_repair_verification
  const unverified = (verification?.triggered === true && verification.verified === false
    && Array.isArray(verification.reasons) && verification.reasons.includes('figure_exclusions'))
    || recordsOf(candidate.ai_review?.issues).some((issue) => issue.code === 'ai_review_figure_exclusion_unconfirmed')
  const parts = uniqueSourceRecords(recordsOf(evidence?.part_refs), 'part_id')
  const byFigure = new Map(Array.from(sources, ([id, source]) => [source.figureId, { ...source, id }]))
  const resolve = (figureId: unknown, partId: unknown) => {
    const source = typeof figureId === 'string' ? byFigure.get(figureId) : null
    return source && source.partId === partId ? source.id : null
  }
  const hints = recordsOf(evidence?.reprint_review).flatMap((item) => {
    if (item.kind !== 'figure' || (item.status !== 'uncertain' && item.status !== 'duplicate')) return []
    const partId = textOf(item.source_part_id)
    const page = partId && parts.get(partId)?.page_no
    if (typeof page !== 'number' || !Number.isInteger(page) || page < 1) return []
    const id = resolve(item.figure_id, partId)
    const other = resolve(item.kept_figure_id, item.kept_source_part_id)
    return [{ id, page, other: id && other !== id ? other : null, additions: item.has_additions === true }]
  })
  return { hints, unverified }
}

function recordsOf(value: unknown): Array<Record<string, unknown>> {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null && !Array.isArray(item))
}

function recordOf(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

/** 提醒审核员核对机器定位的裁图，或在定位不确定时直接查看原图。 */
export function solutionFigureReviewMessage(evidence: unknown): string | null {
  const status = recordOf(recordOf(evidence)?.solution_figure_detection)?.status
  if (status === 'found') return '系统已预选解析配图。请对照解析原图，核对每幅图的线条、标注和顺序，必要时改框后再通过审核。'
  if (status === 'uncertain') return '解析配图定位不确定。请打开解析原图核对。有示意图时，请框选补齐后再审核。'
  return null
}

/** 以当前候选状态判断配图复审，历史配图标记不会让已通过题重新显示待审。 */
export function solutionFigureReviewPending(candidate?: Pick<CandidateDto, 'status' | 'split_evidence' | 'figures'>): boolean {
  if (candidate?.status !== 'review_required' || candidate.split_evidence?.requires_human_review !== true) return false
  const status = recordOf(candidate.split_evidence.solution_figure_detection)?.status
  return solutionFigureReviewMessage(candidate.split_evidence) !== null
    || (status === 'reviewer_selected' && (candidate.figures ?? []).some((figure) => figure.role === 'solution'))
}

function textOf(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

/** 图片解码结论：成功、失败，或当前环境不支持解码。 */
export type ImageDecodeOutcome = 'decoded' | 'failed' | 'unsupported'

/**
 * 用浏览器 Image 解码同一个 blob URL，确认这张图真的能显示。
 *
 * 参数:
 * url: 由取回的 Blob 创建的对象 URL。
 *
 * 返回:
 * decoded → 浏览器解出了这张图；
 * failed → 浏览器明确报告解码失败，调用方必须保持不可批准；
 * unsupported → 当前环境没有 Image.decode（例如测试用的 jsdom），
 * 这时既不把它当成已解码，也不当成解码失败，只保留 <img> onError 的兜底。
 */
export async function probeImageDecodes(url: string): Promise<ImageDecodeOutcome> {
  if (typeof Image !== 'function') return 'unsupported'
  const image = new Image()
  if (typeof image.decode !== 'function') return 'unsupported'
  image.src = url
  try {
    await image.decode()
    return 'decoded'
  } catch {
    return 'failed'
  }
}

/** 解码失败的原因文案；单题的 onError 和批量预检共用同一句。 */
export const PART_IMAGE_PROBLEM = '有片段图像没有解码成功，不能据此通过。'
/** 原页图像解码失败时的统一提示文案。 */
export const PAGE_IMAGE_PROBLEM = '有原页图像没有解码成功，不能据此通过。'
/** 配图图像解码失败时的统一提示文案。 */
export const FIGURE_IMAGE_PROBLEM = '有配图图像没有解码成功，不能据此通过。'

const MATERIAL_DOWNLOAD_CONCURRENCY = 8
const MATERIAL_DECODE_CONCURRENCY = 4

/** 原生 decode 不接收 signal；取消只结束本批等待，不改变探测结果或添加兼容回退。 */
function decodeMaterialImage(url: string, signal: AbortSignal): Promise<ImageDecodeOutcome> {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(signal.reason)
    signal.addEventListener('abort', onAbort, { once: true })
    void probeImageDecodes(url).then((decoded) => {
      signal.removeEventListener('abort', onAbort)
      resolve(decoded)
    }, (reason: unknown) => {
      signal.removeEventListener('abort', onAbort)
      reject(reason)
    })
  })
}

/** 两个独立的 FIFO 队列分别限制下载和解码；解码不能占着网络槽位等待。 */
function materialTaskQueue(limit: number, checkCurrent: () => void) {
  let active = 0
  const waiting: Array<() => void> = []
  return async <T>(task: () => Promise<T>): Promise<T> => {
    if (active >= limit) await new Promise<void>((resolve) => waiting.push(resolve))
    else active += 1
    try {
      checkCurrent()
      return await task()
    } finally {
      // 有等待者时直接移交已占的槽位，防止新任务插队或突破并发上限。
      const next = waiting.shift()
      if (next) next()
      else active -= 1
    }
  }
}

function checkMaterialLoad(signal: AbortSignal, generation: number): void {
  signal.throwIfAborted()
  if (generation !== sourceMaterialCacheGeneration()) {
    throw new Error('确认材料缓存已失效，请重新加载。')
  }
}

/**
 * 配图只从服务端给出的受控路径加载。
 *
 * 参数:
 * candidateId: 当前候选题 id。
 * figure: 确认材料里的一条配图资产。
 *
 * 返回:
 * 候选补图路径 → 候选配图接口；逐题来源配图 → 来源材料接口；原确认包配图 → 导入包接口；
 * 不属于受控路径时返回 null，表示这张配图无法核对。
 */
export function figureLoadTarget(candidateId: string, figure: SourceFigureAssetDto): FigureLoadTarget | null {
  if (figure.path) {
    const sourcePath = SOURCE_FIGURE_RE.exec(figure.path)
    if (sourcePath) {
      const ownerId = sourcePath[1] ?? ''
      const figureId = sourcePath[2] ?? ''
      if (ownerId !== candidateId || !figureId || figureId !== figure.figure_id) return null
      return { kind: 'source', candidateId: ownerId, figureId }
    }
    const candidatePath = CANDIDATE_FIGURE_RE.exec(figure.path)
    if (candidatePath) {
      const ownerId = candidatePath[1] ?? ''
      const artifactId = candidatePath[2] ?? ''
      if (!ownerId || !artifactId || ownerId !== candidateId) return null
      return { kind: 'candidate', candidateId: ownerId, artifactId }
    }
    const bundlePath = CONFIRMED_FIGURE_RE.exec(figure.path)
    if (bundlePath) {
      const jobId = bundlePath[1] ?? ''
      const questionKey = bundlePath[2] ?? ''
      const figureId = bundlePath[3] ?? ''
      if (!jobId || !questionKey || !figureId) return null
      return { kind: 'confirmed', jobId, questionKey, figureId }
    }
    return null
  }
  return figure.artifact_id ? { kind: 'candidate', candidateId, artifactId: figure.artifact_id } : null
}

/**
 * 加载一份完整确认材料：普通来源 PDF、裁片、去重原页与两类配图，同批下载并逐图解码。
 *
 * 参数:
 * expected: 当前候选题 id 与两份摘要，用来拒绝加载到别的材料。
 * problems: 候选题证据里已经登记的材料问题。
 * signal: 切换候选题或重试时用来中止旧请求。
 * urls: 收集本次创建的对象 URL，调用方负责释放。
 * candidateFigures: 候选当前 figures 与 split_evidence；补图资产不在确认包里，必须从这里读。
 * onPreview: 首张片段明确解码成功时的只读预览；URL 所有权仍在 urls，不可据此批准。
 *
 * 返回:
 * 必需资源全部拿到 → ok；任何必需资源没拿到 → failed，调用方必须保持不可批准。
 */
export async function loadSourceMaterials(
  expected: { candidateId: string; bundleHash: string; contentHash: string },
  problems: readonly string[],
  signal: AbortSignal,
  urls: string[],
  candidateFigures?: CandidateFigureSource | null,
  bypassCache = false,
  onPreview?: (preview: SourceMaterialsPreview) => void,
): Promise<SourceMaterialsResult> {
  const generation = sourceMaterialCacheGeneration()
  const checkCurrent = () => checkMaterialLoad(signal, generation)
  checkCurrent()
  // 每次仍向服务端核对授权、材料版本与正文摘要；不能以缓存替代审核门禁。
  let comparison: SourceComparisonDto
  try { comparison = await getSourceComparison(expected.candidateId, signal) } catch (cause) {
    if (!signal.aborted && generation === sourceMaterialCacheGeneration()) {
      clearSourceMaterialCache({ signal, expected, message: toErrorView(cause).message })
    }
    throw cause
  }
  checkCurrent()
  if (!comparisonAgrees(comparison, expected)) {
    const message = '确认材料与当前题目不一致，不能据此通过。'
    clearSourceMaterialCache({ signal, expected, message })
    return { kind: 'failed', message }
  }
  if (comparison.parts.length === 0) return { kind: 'failed', message: '没有可供核对的来源图片。' }
  const signature = materialSignature(comparison)
  const blob = (identity: unknown, load: () => Promise<Blob>) => cachedSourceBlob(
    JSON.stringify([expected.candidateId, signature, identity]), load, signal, bypassCache,
  )
  const partIds = new Set(comparison.parts.map((part) => part.part_id))
  const issues = materialIssues(comparison, problems, partIds)
  try {
    let pdfUrl: string | null = null
    const partUrls: Record<string, string> = {}
    const pageUrls: Record<number, string> = {}
    const figureUrls: Record<string, string> = {}
    const downloadedFigureUrls: string[] = []
    const figureProblems: string[] = []
    const decodeProblems = new Set<string>()
    type MaterialTask = {
      identity: unknown
      load: () => Promise<Blob>
      publish: (url: string) => void
      decodeProblem?: string
      downloadProblem?: () => void
      decoded?: (url: string) => void
    }
    // 先把各类任务完整放入同一张表，再开始调度；首张片段优先，PDF 不阻塞其他类别。
    const partTasks: MaterialTask[] = comparison.parts.map((part, index) => ({
      identity: ['part', part.part_id, part.image_sha256, part.image_path],
      load: () => getCandidateSourcePart(expected.candidateId, part.part_id, signal),
      publish: (url) => { partUrls[part.part_id] = url },
      decodeProblem: PART_IMAGE_PROBLEM,
      decoded: index === 0 ? (url) => onPreview?.({ comparison, partUrls: { [part.part_id]: url } }) : undefined,
    }))
    const tasks: MaterialTask[] = []
    const firstPart = partTasks[0]
    if (firstPart) tasks.push(firstPart)
    // 普通来源沿用逐题 PDF 必须成功的条件；zjw_question 没有逐题 PDF/原页，不额外请求。
    if (comparison.source_type !== 'zjw_question') tasks.push({
      identity: ['pdf', comparison.crop_pdf_sha256, comparison.crop_pdf_path],
      load: () => getCandidateSourcePdf(expected.candidateId, signal),
      publish: (url) => { pdfUrl = url },
    })
    tasks.push(...partTasks.slice(1))
    const pages = new Map<number, string>()
    if (comparison.source_type !== 'zjw_question') comparison.parts.forEach((part) => {
      const located = parseOriginalPage(part.page_preview_path)
      if (located && part.page_no === located.page) pages.set(located.page, located.jobId)
    })
    for (const [page, jobId] of pages) tasks.push({
      identity: ['page', jobId, page],
      load: () => getImportPagePreview(jobId, page, signal),
      publish: (url) => { pageUrls[page] = url },
      decodeProblem: PAGE_IMAGE_PROBLEM,
    })
    // 确认包里的配图 + 候选当前的补图：后者只在候选 figures/figure_refs 里，确认包看不到。
    const figureAssets: LoadedFigureAsset[] = comparison.figure_assets.map((asset) => ({ asset, origin: 'confirmed' as const }))
    const seenFigureKeys = new Set(comparison.figure_assets.map((asset) => figureIdentity(asset)))
    for (const asset of candidateFigureAssets(candidateFigures)) {
      const key = figureIdentity(asset)
      if (seenFigureKeys.has(key)) continue
      seenFigureKeys.add(key)
      figureAssets.push({ asset, origin: 'candidate' })
    }
    figureAssets.forEach(({ asset: figure }, index) => {
      const target = figureLoadTarget(expected.candidateId, figure)
      if (!target) {
        // 没有路径的配图本来就没有图像；有路径却读不到的必须算作材料未就绪。
        if (figure.path) figureProblems[index] = `配图 ${figureLabel(figure)} 的路径无法核对，不能据此通过。`
        return
      }
      tasks.push({
        identity: ['figure', figureIdentity(figure), figure.sha256, target],
        load: () => {
          if (target.kind === 'source') return getCandidateSourceFigure(target.candidateId, target.figureId, signal)
          if (target.kind === 'candidate') return getCandidateFigure(target.candidateId, target.artifactId, signal)
          return loadConfirmedFigure(target.jobId, target.questionKey, target.figureId, signal)
        },
        publish: (url) => { downloadedFigureUrls[index] = url },
        decodeProblem: FIGURE_IMAGE_PROBLEM,
        downloadProblem: () => {
          // 单张配图失败保留其余材料，但仍阻止批准；按资产顺序报告，不取决于返回顺序。
          figureProblems[index] = `配图 ${figureLabel(figure)} 的图像没有加载，不能据此通过。`
        },
      })
    })
    const download = materialTaskQueue(MATERIAL_DOWNLOAD_CONCURRENCY, checkCurrent)
    const decode = materialTaskQueue(MATERIAL_DECODE_CONCURRENCY, checkCurrent)
    const results = await Promise.allSettled(tasks.map(async (task) => {
      let url: string
      try {
        url = await download(async () => {
          const data = await blob(task.identity, task.load)
          checkCurrent()
          const objectUrl = URL.createObjectURL(data)
          urls.push(objectUrl)
          task.publish(objectUrl)
          return objectUrl
        })
      } catch (reason) {
        checkCurrent()
        if (!task.downloadProblem) throw reason
        task.downloadProblem()
        return
      }
      if (!task.decodeProblem) return
      // 每张图取回就排队解码，不等其他下载；网络槽已经释放。unsupported 的语义不变。
      const decoded = await decode(() => decodeMaterialImage(url, signal))
      checkCurrent()
      if (decoded === 'failed') decodeProblems.add(task.decodeProblem)
      else if (decoded === 'decoded') task.decoded?.(url)
    }))
    // 包括解码在内的整批任务全部收尾后才返回，失败清理之后不会再创建对象 URL。
    checkCurrent()
    const failed = results.find((item): item is PromiseRejectedResult => item.status === 'rejected')
    if (failed) throw failed.reason
    figureAssets.forEach(({ asset }, index) => {
      const url = downloadedFigureUrls[index]
      if (url) figureUrls[figureAssetKey(asset)] = url
    })
    issues.push(...figureProblems.filter(Boolean))
    for (const message of [PART_IMAGE_PROBLEM, PAGE_IMAGE_PROBLEM, FIGURE_IMAGE_PROBLEM]) {
      if (decodeProblems.has(message)) issues.push(message)
    }
    if (comparison.source_type !== 'zjw_question'
      && comparison.parts.some((part) => typeof part.page_no === 'number' && !pageUrls[part.page_no])) {
      issues.push('有确认片段缺少对应原页，不能据此通过。')
    }
    return { kind: 'ok', bundle: { comparison, pdfUrl, partUrls, pageUrls, figureUrls, figureAssets, issues } }
  } catch (reason) {
    if (signal.aborted) throw reason
    return { kind: 'failed', message: toErrorView(reason).message }
  }
}

/** 轻量刷新结果：复用成功、材料描述已变需要整包重载，或刷新失败。 */
export type SourceMaterialsRefresh =
  | { kind: 'ok'; bundle: LoadedSourceMaterials }
  | { kind: 'changed' }
  | { kind: 'failed'; message: string }

/**
 * 按新的内容摘要轻量刷新对照：只重取一次 source-comparison，重新核对摘要与材料归属。
 *
 * 参数:
 * expected: 保存后候选题 id 与两份摘要。
 * previous: 上一次成功加载的材料集合（对象 URL 仍在用，由调用方负责释放）。
 * signal: 切换题目或重试时用来中止旧请求。
 *
 * 返回:
 * ok → 已按新摘要重新核对，材料描述未变，沿用 previous 的对象 URL 与问题清单；
 * changed → 材料描述已变（片段/配图/修订号不同），调用方必须整包重载；
 * failed → 新摘要核对不过或请求失败，调用方必须保持不可批准。
 */
export async function refreshSourceMaterials(
  expected: { candidateId: string; bundleHash: string; contentHash: string },
  previous: LoadedSourceMaterials,
  signal: AbortSignal,
): Promise<SourceMaterialsRefresh> {
  const generation = sourceMaterialCacheGeneration()
  try {
    checkMaterialLoad(signal, generation)
    const comparison = await getSourceComparison(expected.candidateId, signal)
    checkMaterialLoad(signal, generation)
    if (!comparisonAgrees(comparison, expected)) {
      const message = '确认材料与当前题目不一致，不能据此通过。'
      clearSourceMaterialCache({ signal, expected, message })
      return { kind: 'failed', message }
    }
    if (materialSignature(comparison) !== materialSignature(previous.comparison)) {
      return { kind: 'changed' }
    }
    return { kind: 'ok', bundle: { ...previous, comparison } }
  } catch (reason) {
    if (signal.aborted) throw reason
    const message = toErrorView(reason).message
    if (generation === sourceMaterialCacheGeneration()) clearSourceMaterialCache({ signal, expected, message })
    return { kind: 'failed', message }
  }
}

async function loadConfirmedFigure(jobId: string, questionKey: string, figureId: string, signal: AbortSignal) {
  const { data } = await api.get<Blob>(
    `/imports/${encodeURIComponent(jobId)}/question-source-bundles/${encodeURIComponent(questionKey)}/figures/${encodeURIComponent(figureId)}`,
    { responseType: 'blob', signal },
  )
  return data
}

function figureLabel(figure: SourceFigureAssetDto): string {
  return figure.figure_id || figure.artifact_id || '未命名'
}

/** 同一条配图资产的合并键：优先 artifact_id，其次受控路径，最后退回原有的显示键。 */
function figureIdentity(figure: SourceFigureAssetDto): string {
  return figure.artifact_id || figure.path || figureAssetKey(figure)
}

function materialIssues(comparison: SourceComparisonDto, problems: readonly string[], partIds: Set<string>): string[] {
  const issues: string[] = []
  if (problems.includes('figure_asset_missing')) issues.push('配图缺失，需要处理后再通过。')
  comparison.figure_assets.forEach((figure) => {
    if (figure.source_part_id && !partIds.has(figure.source_part_id)) {
      issues.push(`配图 ${figureLabel(figure)} 的归属片段不在已确认材料中。`)
    }
  })
  return issues
}
