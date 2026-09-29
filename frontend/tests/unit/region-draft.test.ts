// 模块职责：前端自动化测试（frontend/tests/unit/region-draft.test.ts）。

import { describe, expect, it } from 'vitest'

import {
  createManualRegion,
  draftFromRegions,
  regionsFromDraft,
  requiredWarnings,
  warningsToAccept,
} from '@/features/imports/crop-review/regionDraft'
import type { CropDraft } from '@/features/imports/crop-review/mockData'

/** 服务端会按置信度重新推导警告，所以“已核对”必须是单独存、单独回传的字段。 */
const LOW_CONFIDENCE_QUESTION = {
  question_key: 'q0002',
  question_no: '2',
  source_order: 2,
  confidence: 0.6,
  warnings: ['low_confidence'],
  reviewed: false,
  parts: [{ page_no: 1, rect: [100, 600, 900, 1000], role: 'question' }],
}

const ANSWER_CONTINUATION = {
  question_key: 'q0007',
  question_no: '7',
  source_order: 1,
  confidence: 0.96,
  warnings: [],
  reviewed: true,
  shared_material_keys: ['m0001'],
  parts: [
    {
      part_id: 'body',
      page_no: 4,
      rect: [80.25, 120.5, 470.25, 860.5],
      role: 'question',
      block_ids: ['p4b1', 'p4b2'],
      order: 1,
      column: 1,
      material_key: 'm0001',
      shared_part_id: 'sp0001',
    },
    {
      part_id: 'col2',
      page_no: 4,
      rect: [520, 120.5, 940, 700],
      role: 'continuation',
      block_ids: ['p4b8'],
      order: 2,
      column: 2,
    },
    {
      part_id: 'ans',
      page_no: 1,
      rect: [40, 80, 500, 160],
      role: 'answer',
      block_ids: ['p1a3'],
      order: 3,
      column: 1,
    },
    {
      part_id: 'ans-col2',
      page_no: 1,
      rect: [520.1, 80.2, 900.3, 160.4],
      role: 'continuation',
      block_ids: ['p1a4'],
      order: 4,
      column: 2,
    },
  ],
}

describe('低置信区域的核对标记', () => {
  it('服务端记下核对结果后，重载不会把勾选抹掉', () => {
    const detail = [{ ...LOW_CONFIDENCE_QUESTION, reviewed: true }]

    const draft = draftFromRegions(detail, 'vision')

    expect(draft.questions[0].reviewed).toBe(true)
    expect(requiredWarnings(detail)).toEqual([])
  })

  it('保存修订时把核对标记与清掉的警告一起发回服务端', () => {
    const detail = [LOW_CONFIDENCE_QUESTION]
    const draft = draftFromRegions(detail, 'vision')
    expect(draft.questions[0].reviewed).toBe(false)
    expect(requiredWarnings(detail)).toEqual(['q0002:low_confidence'])

    const afterReview = {
      ...draft,
      questions: draft.questions.map((question) => ({ ...question, reviewed: true })),
    }
    const manifest = regionsFromDraft(afterReview, detail)

    expect(manifest[0].reviewed).toBe(true)
    expect(manifest[0].warnings).toEqual([])
    expect(warningsToAccept(afterReview, detail)).toEqual(['q0002:low_confidence'])
  })
})

describe('区域草稿往返', () => {
  it('保留题干、续栏、答案角色，不把它们改成 question', () => {
    const manifest = regionsFromDraft(draftFromRegions([ANSWER_CONTINUATION], 'mineru'), [ANSWER_CONTINUATION])
    const roles = partList(manifest[0]).map((part) => part.role)

    expect(roles).toEqual(['question', 'continuation', 'answer', 'continuation'])
  })

  it('答案在更前的页码上时，仍按原片段顺序排在题干和续栏之后', () => {
    const manifest = regionsFromDraft(draftFromRegions([ANSWER_CONTINUATION], 'mineru'), [ANSWER_CONTINUATION])
    const parts = partList(manifest[0])

    expect(parts.map((part) => part.part_id)).toEqual(['body', 'col2', 'ans', 'ans-col2'])
    expect(parts.map((part) => part.page_no)).toEqual([4, 4, 1, 1])
    expect(parts.map((part) => part.order)).toEqual([1, 2, 3, 4])
  })

  it('未改动的薄矩形按 0..1000 两位小数原样返回，不抬到 1%', () => {
    const thin = {
      question_key: 'q-thin',
      question_no: '1',
      source_order: 1,
      confidence: 0.99,
      warnings: [],
      reviewed: true,
      parts: [
        { page_no: 2, rect: [10.24, 20.26, 12.2, 21.01], role: 'figure', part_id: 'thin-1', block_ids: ['line'] },
      ],
    }
    const manifest = regionsFromDraft(draftFromRegions([thin], 'vision'), [thin])

    expect(partList(manifest[0])[0]?.rect).toEqual([10.24, 20.26, 12.2, 21.01])
    expect(partList(manifest[0])[0]?.role).toBe('figure')
  })

  it('未修改的清单往返不丢 part_id、来源块和原有关联，也不发明共享材料根', () => {
    const manifest = regionsFromDraft(draftFromRegions([ANSWER_CONTINUATION], 'mineru'), [ANSWER_CONTINUATION])
    const saved = manifest[0]

    expect(saved.shared_material_keys).toEqual(['m0001'])
    expect(saved).not.toHaveProperty('shared_materials')
    expect(partList(saved)).toEqual(ANSWER_CONTINUATION.parts)
  })

  it('旧版清单没有 part_id 时不补必填来源字段', () => {
    const manifest = regionsFromDraft(
      draftFromRegions([LOW_CONFIDENCE_QUESTION], 'vision'),
      [LOW_CONFIDENCE_QUESTION],
    )
    const part = partList(manifest[0])[0]

    expect(part).toEqual({ page_no: 1, rect: [100, 600, 900, 1000], role: 'question' })
  })

  it('重排题目和片段后，ID 与来源块仍跟随着原来的那一块', () => {
    const second = {
      question_key: 'q0008',
      question_no: '8',
      source_order: 2,
      confidence: 0.9,
      warnings: [],
      reviewed: true,
      parts: [
        { part_id: 'q8a', page_no: 6, rect: [10, 10, 400, 200], role: 'question', block_ids: ['p6b1'], order: 1 },
        { part_id: 'q8b', page_no: 5, rect: [10, 400, 400, 700], role: 'solution', block_ids: ['p5b2'], order: 2 },
      ],
    }
    const detail = [ANSWER_CONTINUATION, second]
    const draft = draftFromRegions(detail, 'mineru')
    const reordered: CropDraft = {
      ...draft,
      questions: [...draft.questions].reverse().map((question) => ({
        ...question,
        regions: [...question.regions].reverse(),
      })),
    }
    const manifest = regionsFromDraft(reordered, detail)

    expect(manifest.map((question) => question.question_key)).toEqual(['q0008', 'q0007'])
    expect(partList(manifest[0]).map((part) => part.part_id)).toEqual(['q8b', 'q8a'])
    expect(partList(manifest[0]).map((part) => part.block_ids)).toEqual([['p5b2'], ['p6b1']])
    expect(partList(manifest[1]).map((part) => part.part_id)).toEqual(['ans-col2', 'ans', 'col2', 'body'])
    expect(partList(manifest[1]).map((part) => part.order)).toEqual([4, 3, 2, 1])
  })

  it('非法来源块不会被字符串化成伪造 ID', () => {
    const detail = [{
      question_key: 'q0003',
      question_no: '3',
      source_order: 1,
      confidence: 0.9,
      warnings: [],
      reviewed: true,
      parts: [{
        page_no: 1,
        rect: [10, 10, 200, 200],
        role: 'question',
        block_ids: [{ id: 'forged' }],
        nested: { material_key: 'm' },
      }],
    }]
    const part = partList(regionsFromDraft(draftFromRegions(detail, 'mineru'), detail)[0])[0]

    expect(part).toEqual({ page_no: 1, rect: [10, 10, 200, 200], role: 'question' })
    expect(part).not.toHaveProperty('block_ids')
  })

  it('人工新框使用稳定 manual 标识，并且不带源内容块', () => {
    const first = createManualRegion({ page: 3, x: 8, y: 12, width: 84, height: 18 }, [])
    const second = createManualRegion({ page: 3, x: 8, y: 40, width: 20, height: 8 }, [first.id])
    const draft: CropDraft = {
      mode: 'vision',
      questions: [{
        id: 'manual-q1',
        label: '新题目',
        note: '待分类',
        confidence: 1,
        reviewed: true,
        regions: [second, first],
      }],
    }
    const parts = partList(regionsFromDraft(draft, [])[0])

    expect(first.id).toBe('manual-p1')
    expect(second.id).toBe('manual-p2')
    expect(parts.map((part) => part.part_id)).toEqual(['manual-p2', 'manual-p1'])
    expect(parts.every((part) => part.source === 'manual_region')).toBe(true)
    expect(parts.every((part) => !Object.prototype.hasOwnProperty.call(part, 'block_ids'))).toBe(true)
    expect(draft.questions[0].regions.map((region) => region.id)).toEqual(['manual-p2', 'manual-p1'])
  })
})

function partList(question: Record<string, unknown> | undefined): Array<Record<string, unknown>> {
  if (!question || !Array.isArray(question.parts)) return []
  return question.parts.filter((part): part is Record<string, unknown> => (
    typeof part === 'object' && part !== null && !Array.isArray(part)
  ))
}
