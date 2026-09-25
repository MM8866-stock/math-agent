import type { CandidateDto, SourceComparisonDto, SourceComparisonPartDto } from '@/lib/api'

const HASH_RE = /^[0-9a-f]{64}$/
const PAGE_PREVIEW_RE = /^\/api\/v1\/imports\/([^/]{1,80})\/pages\/([1-9]\d*)\/preview$/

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
