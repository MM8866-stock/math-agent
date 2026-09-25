import type { CandidateDto, SourceComparisonDto, SourceComparisonPartDto, SourceFigureAssetDto } from '@/lib/api'
import { api, getCandidateFigure, getCandidateSourcePart, getCandidateSourcePdf, getImportPagePreview, getSourceComparison } from '@/lib/api'
import { toErrorView } from '@/lib/view-models/errors'

const HASH_RE = /^[0-9a-f]{64}$/
const PAGE_PREVIEW_RE = /^\/api\/v1\/imports\/([^/]{1,80})\/pages\/([1-9]\d*)\/preview$/

const CANDIDATE_FIGURE_RE = /^\/api\/v1\/question-candidates\/([^/]{1,80})\/figures\/([^/]{1,80})$/
const CONFIRMED_FIGURE_RE = /^\/api\/v1\/imports\/([^/]{1,80})\/question-source-bundles\/([^/]{1,80})\/figures\/([^/]{1,80})$/

export type SourceReviewMode = 'legacy' | 'confirmed' | 'incomplete'

export interface ConfirmedSourceHashes {
  bundleHash: string
  contentHash: string
}

export function sourceReviewMode(candidate: Pick<CandidateDto, 'bundle_hash' | 'content_hash'>): SourceReviewMode {
  const bundle = candidate.bundle_hash
  const content = candidate.content_hash
  const bundlePresent = typeof bundle === 'string' && bundle.length > 0
  const contentPresent = typeof content === 'string' && content.length > 0
  if (!bundlePresent && !contentPresent) return 'legacy'
  if (bundlePresent && contentPresent && HASH_RE.test(bundle) && HASH_RE.test(content)) return 'confirmed'
  return 'incomplete'
}

export function confirmedSourceHashes(
  candidate: Pick<CandidateDto, 'bundle_hash' | 'content_hash'>,
): ConfirmedSourceHashes | null {
  if (sourceReviewMode(candidate) !== 'confirmed') return null
  return { bundleHash: candidate.bundle_hash ?? '', contentHash: candidate.content_hash ?? '' }
}

export function shortHash(value: string): string {
  return value.slice(0, 12)
}

export function roleLabel(role: string | null): string {
  if (role === 'question') return '题面'
  if (role === 'continuation') return '续页'
  if (role === 'answer') return '答案'
  if (role === 'solution') return '解析'
  if (role === 'figure') return '配图'
  if (role === 'material') return '共享材料'
  if (!role) return '角色未知'
  return `角色未知（${role}）`
}

export function fieldLabel(field: string): string {
  if (field === 'stem_markdown' || field === 'stem') return '题干'
  if (field === 'options') return '选项'
  if (field === 'answer') return '答案'
  if (field === 'solution') return '解析'
  if (field === 'formulas') return '公式'
  return field
}

export function sourceStateLabel(state: string | null | undefined): string {
  if (state === 'source_absent') return '原卷没有'
  if (state === 'not_selected') return '未纳入'
  if (!state) return '未知'
  return `未知（${state}）`
}

export function parseOriginalPage(path: string | undefined): { jobId: string; page: number } | null {
  if (!path) return null
  const match = PAGE_PREVIEW_RE.exec(path)
  if (!match) return null
  const jobId = match[1]
  const page = Number(match[2])
  if (!jobId || !Number.isInteger(page)) return null
  return { jobId, page }
}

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

export function evidenceProblems(value: unknown): string[] {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return []
  const problems = (value as { problems?: unknown }).problems
  if (!Array.isArray(problems)) return []
  return problems.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
}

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

export function rectWithinPart(
  outer: readonly [number, number, number, number],
  inner: readonly [number, number, number, number],
): boolean {
  return inner[0] >= outer[0] && inner[1] >= outer[1] && inner[2] <= outer[2] && inner[3] <= outer[3]
    && inner[2] > inner[0] && inner[3] > inner[1]
}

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

export type ReviewTokens =
  | { kind: 'legacy' }
  | { kind: 'incomplete' }
  | { kind: 'confirmed'; bundleHash: string; contentHash: string }

export function reviewTokens(candidate: Pick<CandidateDto, 'bundle_hash' | 'content_hash'>): ReviewTokens {
  const mode = sourceReviewMode(candidate)
  if (mode === 'legacy') return { kind: 'legacy' }
  if (mode !== 'confirmed') return { kind: 'incomplete' }
  const hashes = confirmedSourceHashes(candidate)
  if (!hashes) return { kind: 'incomplete' }
  return { kind: 'confirmed', bundleHash: hashes.bundleHash, contentHash: hashes.contentHash }
}

export function reopenCropRequested(details: unknown): boolean {
  return typeof details === 'object' && details !== null && !Array.isArray(details)
    && (details as { reopen_crop?: unknown }).reopen_crop === true
}


export interface LoadedSourceMaterials {
  comparison: SourceComparisonDto
  pdfUrl: string
  partUrls: Record<string, string>
  pageUrls: Record<number, string>
  figureUrls: Record<string, string>
  issues: string[]
}

export type SourceMaterialsResult =
  | { kind: 'ok'; bundle: LoadedSourceMaterials }
  | { kind: 'failed'; message: string }

export type FigureLoadTarget =
  | { kind: 'candidate'; candidateId: string; artifactId: string }
  | { kind: 'confirmed'; jobId: string; questionKey: string; figureId: string }

export function figureAssetKey(figure: Pick<SourceFigureAssetDto, 'artifact_id' | 'figure_id'>): string {
  return figure.artifact_id || figure.figure_id || 'missing'
}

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
export const PAGE_IMAGE_PROBLEM = '有原页图像没有解码成功，不能据此通过。'
export const FIGURE_IMAGE_PROBLEM = '有配图图像没有解码成功，不能据此通过。'

async function imagesDecode(urls: readonly string[]): Promise<boolean> {
  if (!urls.length) return true
  const outcomes = await Promise.all(urls.map((url) => probeImageDecodes(url)))
  return !outcomes.includes('failed')
}

/**
 * 配图只从服务端给出的受控路径加载。
 *
 * 参数:
 * candidateId: 当前候选题 id。
 * figure: 确认材料里的一条配图资产。
 *
 * 返回:
 * 候选补图路径 → 候选配图接口；原确认包配图路径 → 导入包接口；
 * 两种受控路径都不是时返回 null，表示这张配图无法核对。
 */
export function figureLoadTarget(candidateId: string, figure: SourceFigureAssetDto): FigureLoadTarget | null {
  if (figure.path) {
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
 * 加载一份确认材料：逐题 PDF、每段图像、对应原页和两类配图。
 *
 * 参数:
 * expected: 当前候选题 id 与两份摘要，用来拒绝加载到别的材料。
 * problems: 候选题证据里已经登记的材料问题。
 * signal: 切换候选题或重试时用来中止旧请求。
 * urls: 收集本次创建的对象 URL，调用方负责释放。
 *
 * 返回:
 * 必需资源全部拿到 → ok；任何必需资源没拿到 → failed，调用方必须保持不可批准。
 */
export async function loadSourceMaterials(
  expected: { candidateId: string; bundleHash: string; contentHash: string },
  problems: readonly string[],
  signal: AbortSignal,
  urls: string[],
): Promise<SourceMaterialsResult> {
  const comparison = await getSourceComparison(expected.candidateId, signal)
  if (!comparisonAgrees(comparison, expected)) {
    return { kind: 'failed', message: '确认材料与当前题目不一致，不能据此通过。' }
  }
  const partIds = new Set(comparison.parts.map((part) => part.part_id))
  const issues = materialIssues(comparison, problems, partIds)
  try {
    const pdf = await getCandidateSourcePdf(expected.candidateId, signal)
    const pdfUrl = URL.createObjectURL(pdf)
    urls.push(pdfUrl)
    const partUrls: Record<string, string> = {}
    for (const part of comparison.parts) {
      const blob = await getCandidateSourcePart(expected.candidateId, part.part_id, signal)
      const url = URL.createObjectURL(blob)
      urls.push(url)
      partUrls[part.part_id] = url
    }
    const pageUrls: Record<number, string> = {}
    const pages = new Map<number, string>()
    comparison.parts.forEach((part) => {
      const located = parseOriginalPage(part.page_preview_path)
      if (located && part.page_no === located.page) pages.set(located.page, located.jobId)
    })
    for (const [page, jobId] of pages) {
      const blob = await getImportPagePreview(jobId, page, signal)
      const url = URL.createObjectURL(blob)
      urls.push(url)
      pageUrls[page] = url
    }
    const figureUrls: Record<string, string> = {}
    for (const figure of comparison.figure_assets) {
      const target = figureLoadTarget(expected.candidateId, figure)
      if (!target) {
        // 没有路径的配图本来就没有图像；有路径却读不到的必须算作材料未就绪。
        if (!figure.path) continue
        issues.push(`配图 ${figureLabel(figure)} 的路径无法核对，不能据此通过。`)
        continue
      }
      try {
        const blob = target.kind === 'candidate'
          ? await getCandidateFigure(target.candidateId, target.artifactId, signal)
          : await loadConfirmedFigure(target.jobId, target.questionKey, target.figureId, signal)
        const url = URL.createObjectURL(blob)
        urls.push(url)
        figureUrls[figureAssetKey(figure)] = url
      } catch (figureError) {
        // 一张配图没加载不丢弃整份材料，但必须让它不能通过。
        if (signal.aborted) throw figureError
        issues.push(`配图 ${figureLabel(figure)} 的图像没有加载，不能据此通过。`)
      }
    }
    // 光有 HTTP 200 不够：同一个 Blob 要让浏览器真的解出图像，才有资格批准。
    const decodeChecks: Array<{ urls: readonly string[]; message: string }> = [
      { urls: Object.values(partUrls), message: PART_IMAGE_PROBLEM },
      { urls: Object.values(pageUrls), message: PAGE_IMAGE_PROBLEM },
      { urls: Object.values(figureUrls), message: FIGURE_IMAGE_PROBLEM },
    ]
    for (const check of decodeChecks) {
      if (await imagesDecode(check.urls)) continue
      issues.push(check.message)
    }
    const missingPage = comparison.parts.some((part) => typeof part.page_no === 'number' && !pageUrls[part.page_no])
    if (missingPage) issues.push('有确认片段缺少对应原页，不能据此通过。')
    return { kind: 'ok', bundle: { comparison, pdfUrl, partUrls, pageUrls, figureUrls, issues } }
  } catch (reason) {
    if (signal.aborted) throw reason
    return { kind: 'failed', message: toErrorView(reason).message }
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
