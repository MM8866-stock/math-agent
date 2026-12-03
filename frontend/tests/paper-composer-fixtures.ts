// 模块职责：组卷状态与刷新恢复测试共用的完整 DTO 夹具（非页面样例）。

import type {
  ComposerConditions,
  ComposerOptions,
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

// ---- Task7 页面/详情/快照夹具：合法身份、Options、带选项与配图的连续卷 ----

export const identityA = { user_id: ownerA, role: 'user' as const }

const taxonomyId = '11111111-1111-4111-8111-111111111111'

export const composerOptions: ComposerOptions = {
  subject: 'math',
  stage: 'high_school',
  question_types: ['choice', 'fill_blank', 'subjective', 'proof'],
  limits: { per_type_min: 0, per_type_max: 200, total_min: 1, total_max: 200 },
  taxonomies: [
    {
      taxonomy: {
        version_id: taxonomyId,
        version_key: 'math-hs-2026',
        title: '高中数学知识目录',
        content_hash: 'd'.repeat(64),
        course_scopes: ['hs_required'],
        entry_count: 2,
        status: 'published',
        published_at: '2026-01-01T00:00:00Z',
      },
      entries: [
        {
          stable_id: '11111111-1111-4111-8111-111111111121',
          name: '函数与导数',
          category: 'knowledge',
          parent_stable_id: null,
          course_scope: 'hs_required',
          aliases: null,
          description: null,
        },
        {
          stable_id: '11111111-1111-4111-8111-111111111122',
          name: '三角函数',
          category: 'knowledge',
          parent_stable_id: null,
          course_scope: 'hs_required',
          aliases: null,
          description: null,
        },
      ],
    },
  ],
  difficulty_options: ['any'],
  scales: [],
}

// 新服务端返回完整四档；旧服务端仅 any 的兼容路径继续由 composerOptions 覆盖。
export const composerOptionsEstimated: ComposerOptions = {
  ...composerOptions,
  difficulty_options: ['any', 'estimated_easy', 'estimated_medium', 'estimated_hard'],
}

export const conditionsEstimatedMedium: ComposerConditions = {
  ...conditionsA,
  difficulty: 'estimated_medium',
}

export const previewEstimatedMedium: PaperView = {
  ...previewA,
  id: '00000000-0000-0000-0000-000000000030',
  conditions: conditionsEstimatedMedium,
  preview_hash: 'c'.repeat(64),
}

export const generationResultEstimatedMedium: GenerationResult = {
  result_status: 'complete',
  counts: countsA,
  preview: previewEstimatedMedium,
}

const richSnapshot = {
  ...snapshotA,
  options_json: {
    options: [
      { label: 'A', text: '选项甲' },
      { label: 'B', text: '选项乙' },
    ],
  },
  figures: [
    {
      artifact_id: '00000000-0000-0000-0000-0000000000f1',
      path: '题图 1',
      role: 'stem',
      option_label: null,
    },
    {
      artifact_id: '00000000-0000-0000-0000-0000000000f2',
      path: '题图 2',
      role: null,
      option_label: 'A',
    },
    {
      artifact_id: '00000000-0000-0000-0000-0000000000f3',
      path: '题图 3',
      role: null,
      option_label: 'B',
    },
    {
      artifact_id: '00000000-0000-0000-0000-0000000000f4',
      path: '题图 4',
      role: 'solution',
      option_label: null,
    },
  ],
}

const richCounts: Record<QuestionKind, CountRow> = {
  ...countsA,
  choice: { requested: 2, available: 2, actual: 2, shortfall: 0 },
}

const richConditions: ComposerConditions = {
  ...conditionsA,
  counts: { choice: 2, fill_blank: 0, subjective: 0, proof: 0 },
}

export const previewRich: PaperView = {
  ...previewA,
  id: '00000000-0000-0000-0000-000000000040',
  conditions: richConditions,
  preview_hash: 'e'.repeat(64),
  counts: richCounts,
  items: [
    {
      id: '00000000-0000-0000-0000-000000000041',
      position: 1,
      snapshot_id: '00000000-0000-0000-0000-000000000042',
      source_question_id: '00000000-0000-0000-0000-000000000043',
      source_available: true,
      snapshot: richSnapshot,
    },
    {
      id: '00000000-0000-0000-0000-000000000044',
      position: 2,
      snapshot_id: '00000000-0000-0000-0000-000000000045',
      source_question_id: '00000000-0000-0000-0000-000000000046',
      source_available: false,
      snapshot: {
        ...richSnapshot,
        stem_text: '第二题：2+2等于多少？',
        options_json: null,
        answer_text: '4',
        solution_text: '2+2=4。',
        figures: [],
      },
    },
  ],
}

export const savedRich: PaperView & { title: string } = {
  ...previewRich,
  state: 'saved',
  title: '测试保存卷',
  saved_at: '2026-11-08T01:00:00Z',
  expires_at: null,
}

const partialConditions: ComposerConditions = {
  ...conditionsA,
  counts: { choice: 2, fill_blank: 0, subjective: 0, proof: 0 },
}

export const partialResult: GenerationResult = {
  result_status: 'partial',
  counts: {
    ...countsA,
    choice: { requested: 2, available: 1, actual: 1, shortfall: 1 },
  },
  preview: {
    ...previewA,
    conditions: partialConditions,
    result_status: 'partial',
    counts: {
      ...countsA,
      choice: { requested: 2, available: 1, actual: 1, shortfall: 1 },
    },
  },
}

export const emptyResult: GenerationResult = {
  result_status: 'empty',
  counts: {
    choice: { requested: 1, available: 0, actual: 0, shortfall: 1 },
    fill_blank: zeroRow,
    subjective: zeroRow,
    proof: zeroRow,
  },
  preview: null,
}
