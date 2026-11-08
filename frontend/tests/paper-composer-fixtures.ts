// 模块职责：组卷状态与刷新恢复测试共用的完整 DTO 夹具（非页面样例）。

import type {
  ComposerConditions,
  CountRow,
  GenerationResult,
  PaperView,
  QuestionKind,
} from '@/features/paper-composer/types'

export const ownerA = '00000000-0000-0000-0000-0000000000a1'
export const ownerB = '00000000-0000-0000-0000-0000000000b2'

export const requestKeyA = '00000000-0000-0000-0000-0000000000c1'
export const requestKeyB = '00000000-0000-0000-0000-0000000000c2'

const zeroRow: CountRow = { requested: 0, available: 0, actual: 0, shortfall: 0 }

export const countsA: Record<QuestionKind, CountRow> = {
  choice: { requested: 1, available: 1, actual: 1, shortfall: 0 },
  fill_blank: zeroRow,
  subjective: zeroRow,
  proof: zeroRow,
}

export const countsB: Record<QuestionKind, CountRow> = {
  choice: { requested: 2, available: 2, actual: 2, shortfall: 0 },
  fill_blank: zeroRow,
  subjective: zeroRow,
  proof: zeroRow,
}

export const conditionsA: ComposerConditions = {
  knowledge_mode: 'all',
  taxonomy_version_id: null,
  knowledge_ids: [],
  difficulty: 'any',
  counts: { choice: 1, fill_blank: 0, subjective: 0, proof: 0 },
}

export const conditionsB: ComposerConditions = {
  ...conditionsA,
  counts: { ...conditionsA.counts, choice: 2 },
}

const snapshotA = {
  question_number: null,
  question_type: 'choice',
  subject: 'math',
  stage: 'high_school',
  grade: null,
  stem_text: '测试题：1+1等于多少？',
  options_json: null,
  answer_text: '2',
  solution_text: '按整数加法计算。',
  notes_text: null,
  formulas: [],
  content_provenance: null,
  figures: [],
  metadata: {},
  sources: [],
  matching_basis: {},
}

export const previewA: PaperView = {
  id: '00000000-0000-0000-0000-000000000010',
  state: 'preview',
  result_status: 'complete',
  title: null,
  conditions: conditionsA,
  preview_hash: 'a'.repeat(64),
  created_at: '2026-11-08T00:00:00Z',
  expires_at: '2026-11-09T00:00:00Z',
  saved_at: null,
  counts: countsA,
  items: [
    {
      id: '00000000-0000-0000-0000-000000000011',
      position: 1,
      snapshot_id: '00000000-0000-0000-0000-000000000012',
      source_question_id: '00000000-0000-0000-0000-000000000013',
      source_available: true,
      snapshot: snapshotA,
    },
  ],
}

export const previewB: PaperView = {
  ...previewA,
  id: '00000000-0000-0000-0000-000000000020',
  conditions: conditionsB,
  preview_hash: 'b'.repeat(64),
  counts: countsB,
  items: [
    previewA.items[0],
    {
      ...previewA.items[0],
      id: '00000000-0000-0000-0000-000000000021',
      position: 2,
      snapshot_id: '00000000-0000-0000-0000-000000000022',
      source_question_id: '00000000-0000-0000-0000-000000000023',
      snapshot: { ...snapshotA, stem_text: '测试题：2+2等于多少？', answer_text: '4' },
    },
  ],
}

export const savedA: PaperView & { title: string } = {
  ...previewA,
  state: 'saved',
  title: '测试保存卷',
  saved_at: '2026-11-08T01:00:00Z',
  expires_at: null,
}

export const generationResultA: GenerationResult = {
  result_status: 'complete',
  counts: countsA,
  preview: previewA,
}

export const generationResultB: GenerationResult = {
  result_status: 'complete',
  counts: countsB,
  preview: previewB,
}
