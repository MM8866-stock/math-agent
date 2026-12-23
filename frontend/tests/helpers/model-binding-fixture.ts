import type { EmbeddingRebuildDto, ModelBindingDto, ModelBindingPurposeDto } from '@/lib/api'

export const MODEL_ROLES = [
  'question_extract_vision',
  'question_review',
  'question_secondary_review',
  'question_solution_generation',
  'english_collocation_grading',
  'question_embedding',
] as const

export type ModelRole = typeof MODEL_ROLES[number]

export function modelBindingPurpose(
  purpose: ModelRole,
  versions: ModelBindingDto[] = [],
  latest_rebuild: EmbeddingRebuildDto | null = null,
): ModelBindingPurposeDto {
  return {
    purpose,
    active: versions.find((binding) => binding.status === 'active') ?? null,
    ready: versions.find((binding) => binding.status === 'ready') ?? null,
    draft: versions.find((binding) => binding.status === 'draft') ?? null,
    versions,
    latest_rebuild,
  }
}

export function modelBindingList(...configured: ModelBindingPurposeDto[]): ModelBindingPurposeDto[] {
  return MODEL_ROLES.map((role) => configured.find(({ purpose }) => purpose === role) ?? modelBindingPurpose(role))
}
