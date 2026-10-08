import type { CandidateDto } from '@/lib/api'
import { loadSourceMaterials } from './sourceReview'

export async function batchMaterialProblem(
  candidateId: string,
  tokens: { bundleHash: string; contentHash: string },
  problems: readonly string[],
  signal: AbortSignal,
  created: string[],
  candidate: Pick<CandidateDto, 'figures' | 'split_evidence'>,
): Promise<string | null> {
  const materials = await loadSourceMaterials(
    { candidateId, bundleHash: tokens.bundleHash, contentHash: tokens.contentHash },
    problems, signal, created,
    { figures: candidate.figures, evidence: candidate.split_evidence },
  )
  const problem = materials.kind === 'failed' ? materials.message : materials.bundle.issues[0] ?? null
  return problem ? `有题目的确认材料没有就绪：${problem} 不能批量通过，请逐题审核，不会自动提交。` : null
}
