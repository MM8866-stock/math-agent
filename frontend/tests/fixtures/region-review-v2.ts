// 模块职责：前端自动化测试（frontend/tests/fixtures/region-review-v2.ts）。

import type { RegionDetailV2Dto, RegionPartV2Dto, RegionQuestionV2Dto } from '@/lib/api'

export const EVIDENCE_HASH = 'a'.repeat(64)
export const BUNDLE_HASH = 'b'.repeat(64)
export const WARNING_TOKEN = 'r1:aaaaaaaaaaaa:b1:touching_edge:123456789012'

export function v2Part(overrides: Partial<RegionPartV2Dto> = {}): RegionPartV2Dto {
  return {
    part_id: 'q1p1', page_no: 1, rect: [100.12, 200.23, 800.34, 400.45], role: 'question',
    source: 'blocks', block_ids: ['b1'], column: 0, ...overrides,
  }
}

export function v2Question(overrides: Partial<RegionQuestionV2Dto> = {}): RegionQuestionV2Dto {
  return {
    question_key: 'q1', source_order: 1, question_no: '1', section_key: 's1', confidence: 1,
    valid: true, errors: [], warnings: [], reviewed: false, shared_material_keys: [],
    answer_status: 'source_absent', solution_status: 'not_selected', parts: [v2Part()],
    preview_urls: [], draft_bundle_hash: BUNDLE_HASH, pdf_url: '/readonly', ...overrides,
  }
}

export function regionV2Detail(overrides: Partial<RegionDetailV2Dto> = {}): RegionDetailV2Dto {
  return {
    job_id: 'v2-job', schema_version: 'question-regions-v2', pipeline_version: 'mineru-region-v1',
    revision: 1, confirmed_revision: null, recognition_mode: 'vision_llm', status: 'awaiting_region_review',
    route: 'mineru_blocks', route_reason: null, route_note: null, evidence_hash: EVIDENCE_HASH,
    page_count: 2, pages: [{ page_no: 1, width: 600, height: 800 }, { page_no: 2, width: 600, height: 800 }],
    coverage_pages: [1, 2],
    blocks: [
      { id: 'b1', page_no: 1, rect: [100, 200, 800, 400], text: '1. 原始 OCR 文本', kind: 'text', label_input: true, reading_order: 1 },
      { id: 'footer', page_no: 2, rect: [100, 950, 800, 970], text: '页脚证据', kind: 'text', label_input: true },
    ],
    diagnostics: [], hard_errors: [], warning_tokens: [], questions: [v2Question()],
    shared_materials: [], manual_regions: [], block_overrides: [], part_evidence: [],
    draft_bundle_hashes: { q1: BUNDLE_HASH },
    bundle_confirmation: { active: false, confirmed_revision: null, questions: {} },
    errors: [], low_confidence: [], ...overrides,
  }
}
