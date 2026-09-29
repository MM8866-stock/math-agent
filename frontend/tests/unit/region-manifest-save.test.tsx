// 模块职责：前端自动化测试（frontend/tests/unit/region-manifest-save.test.tsx）。

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { CropReviewJob } from '@/features/imports/crop-review/CropReviewJob'
import { createManualRegion, draftFromRegions, manifestFromDraft, manualRegionIds } from '@/features/imports/crop-review/regionDraft'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const question = {
  question_key: 'q1', source_order: 1, question_no: '1', confidence: 1,
  valid: true, errors: [], warnings: [], reviewed: true, preview_urls: ['/readonly'],
  parts: [{ page_no: 1, rect: [10.24, 20.26, 810.2, 221.01], role: 'question' }],
}
const detail = {
  job_id: 'save-job', revision: 1, confirmed_revision: null, status: 'awaiting_region_review',
  recognition_mode: 'vision_llm', route: null, route_reason: null, route_note: null,
  page_count: 1, questions: [question], errors: [], low_confidence: [],
}

afterEach(() => vi.restoreAllMocks())

describe('保存区域清单的版本兼容', () => {
  it('旧任务手工新增后实际 PUT 只发送 v1 接受的片段字段', async () => {
    const requests: unknown[] = []
    URL.createObjectURL = vi.fn(() => 'blob:save-page')
    URL.revokeObjectURL = vi.fn()
    server.use(
      http.get(`${BASE}/imports/save-job/regions`, () => HttpResponse.json(detail)),
      http.get(`${BASE}/imports/save-job/pages/1/preview`, () => new HttpResponse(new Blob(['png']))),
      http.put(`${BASE}/imports/save-job/regions`, async ({ request }) => {
        requests.push(await request.json())
        return HttpResponse.json({ ...detail, revision: 2 })
      }),
    )
    const user = userEvent.setup()
    render(<CropReviewJob jobId="save-job" />)
    await user.click(await screen.findByRole('button', { name: '添加片段' }))
    await user.click(screen.getByRole('button', { name: '保存修订' }))
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toEqual({
      expected_revision: 1,
      manifest: {
        schema_version: 'question-regions-v1',
        questions: [{
          ...question, preview_urls: undefined,
          parts: [question.parts[0], { page_no: 1, rect: [80, 251.01, 920, 431.01], role: 'question' }],
        }],
      },
    })
  })

  it('v2 往返保留后端可写的题目、片段、共享、补框和块覆盖，移除只读资源', () => {
    const parts = [
      { part_id: 'q1-solution', page_no: 4, rect: [10.24, 20.26, 12.2, 21.01], role: 'solution', source: 'manual_override', block_ids: ['b4'], column: 2, reason: '调整薄片段范围', replaces_block_ids: ['b4'], order: 3, preview_urls: ['/wrong'] },
      { part_id: 'q1-body', page_no: 1, rect: [100, 200, 800, 400], role: 'question', source: 'blocks', block_ids: ['b1'], column: 1 },
      { part_id: 'm1-p1', shared_part_id: 'm1-p1', material_key: 'm1', page_no: 1, rect: [10, 10, 800, 80], role: 'material', source: 'shared_material', block_ids: ['m'], column: 0 },
    ]
    const v2 = {
      ...detail, schema_version: 'question-regions-v2', pipeline_version: 'mineru-region-v1',
      evidence_hash: 'e'.repeat(64), draft_bundle_hashes: { q1: 'h'.repeat(64) },
      questions: [{ ...question, parts, section_key: 's1', shared_material_keys: ['m1'], answer_status: 'not_selected', solution_status: 'linked', draft_bundle_hash: 'h'.repeat(64), pdf_url: '/readonly' }],
      shared_materials: [{ material_key: 'm1', question_keys: ['q1'], parts: [{ ...parts[2], source: 'blocks' }] }],
      manual_regions: [{ manual_id: 'manual-p1', owner_type: 'shared_material', owner_key: 'm1', question_key: 'q1', role: 'material', page_no: 1, rect: [10, 10, 800, 80], reason: '扩大材料范围', replaces_block_ids: ['m'] }],
      block_overrides: [{ block_id: 'footer', suppressed: true, reason: '页脚不属于题目', owner_type: 'excluded', owner_key: null, role: 'page_furniture', disposition: 'excluded', rect: [0, 900, 1000, 1000] }],
    }
    const result = manifestFromDraft(draftFromRegions(v2.questions, 'vision'), v2)
    expect(result).toEqual({
      schema_version: 'question-regions-v2', errors: [],
      questions: [{
        ...question, preview_urls: undefined,
        parts: [{ ...parts[0], order: undefined, preview_urls: undefined }, parts[1], parts[2]],
        section_key: 's1', shared_material_keys: ['m1'], answer_status: 'not_selected', solution_status: 'linked',
      }],
      shared_materials: v2.shared_materials,
      manual_regions: v2.manual_regions,
      block_overrides: v2.block_overrides,
    })
    expect(JSON.stringify(result)).not.toMatch(/preview_urls|pdf_url|draft_bundle_hash|evidence_hash|pipeline_version|"order"/)
  })

  it('只有缺省版本按 v1 保存，不把未知版本伪装成 v1', () => {
    const draft = draftFromRegions(detail.questions, 'vision')
    expect(manifestFromDraft(draft, detail).schema_version).toBe('question-regions-v1')
    expect(() => manifestFromDraft(draft, { ...detail, schema_version: 'question-regions-v9' })).toThrow('不支持')
  })

  it('新框编号覆盖全清单的手工 ID，已有 ID 不改写', () => {
    const source = {
      ...detail,
      questions: [{ ...question, parts: [{ ...question.parts[0], part_id: 'manual-p3', source: 'manual_region', reason: '补题干' }] }],
      manual_regions: [{ manual_id: 'manual-p1' }],
      shared_materials: [{ material_key: 'm1', parts: [{ ...question.parts[0], part_id: 'manual-p2' }] }],
    }
    const draft = draftFromRegions(source.questions, 'vision')
    const added = createManualRegion({ page: 1, x: 1, y: 30, width: 20, height: 10 }, manualRegionIds(draft, source))
    expect(added.id).toBe('manual-p4')
    expect(draft.questions[0]?.regions[0]?.sourceFields?.part_id).toBe('manual-p3')
    expect(source.manual_regions[0]?.manual_id).toBe('manual-p1')
  })
})
