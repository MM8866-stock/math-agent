// 模块职责：前端自动化测试（frontend/tests/unit/region-v2-draft.test.ts）。

import { describe, expect, it } from 'vitest'

import {
  addManualPart, addQuestion, deletePart, deleteQuestion, mergeQuestion, movePart,
  setQuestionStatus, setSharedReferences, splitQuestion, updateQuestionPart,
  updateSharedPart, upsertBlockOverride, v2DraftFromDetail, v2LocalIssues,
  deleteSharedPart, moveSharedPart,
} from '@/features/imports/crop-review/regionV2Draft'
import { manifestForSave } from '@/features/imports/crop-review/regionDraft'
import { regionV2Detail, v2Part, v2Question } from '../fixtures/region-review-v2'

function sharedDraft() {
  const material = v2Part({ part_id: 'm1p1', role: 'material', block_ids: ['m'], rect: [10, 10, 800, 80] })
  const reference = { ...material, source: 'shared_material' as const, material_key: 'm1', shared_part_id: 'm1p1' }
  return v2DraftFromDetail(regionV2Detail({
    questions: [
      v2Question({ shared_material_keys: ['m1'], parts: [reference, v2Part()] }),
      v2Question({ question_key: 'q2', source_order: 2, shared_material_keys: ['m1'], parts: [reference, v2Part({ part_id: 'q2p1', page_no: 2, block_ids: ['b2'] })] }),
    ],
    shared_materials: [{ material_key: 'm1', question_keys: ['q1', 'q2'], parts: [material] }],
  }))
}

describe('第一次审核的有效修订草稿', () => {
  it('共享范围只有一份 canonical，改任一引用时同步所有题且不改旧 ID', () => {
    const initial = sharedDraft()
    const updated = updateQuestionPart(initial, 'q2', 'm1p1', { rect: [5.25, 6.75, 900, 90], reason: '原材料范围漏掉第一行' })
    expect(updated.shared_materials).toHaveLength(1)
    expect(updated.shared_materials[0]?.parts[0]?.part_id).toBe('m1p1')
    for (const question of updated.questions) {
      const ref = question.parts.find((part) => part.material_key === 'm1')
      expect(ref?.rect).toEqual([5.25, 6.75, 900, 90])
      expect(ref?.role).toBe('material')
      expect(ref?.shared_part_id).toBe('m1p1')
    }
    expect(initial.shared_materials[0]?.parts[0]?.rect).toEqual([10, 10, 800, 80])
    expect(manifestForSave(updated)).not.toHaveProperty('draft_bundle_hashes')
  })

  it('共享引用变更同时更新 question_keys、题目引用和片段', () => {
    const updated = setSharedReferences(sharedDraft(), 'm1', ['q2'])
    expect(updated.shared_materials[0]?.question_keys).toEqual(['q2'])
    expect(updated.questions[0]?.shared_material_keys).toEqual([])
    expect(updated.questions[0]?.parts.some((part) => part.role === 'material')).toBe(false)
    expect(updated.questions[1]?.shared_material_keys).toEqual(['m1'])
    expect(updated.questions[1]?.parts.filter((part) => part.role === 'material')).toHaveLength(1)
  })

  it('补框自动记录真实操作，填写后保存 owner、替代块和两位小数坐标', () => {
    const draft = addManualPart(v2DraftFromDetail(regionV2Detail()), 'question', 'q1', 2)
    const part = draft.questions[0]?.parts.find((item) => item.source === 'manual_region')
    expect(part?.part_id).toBe('manual-p1')
    expect(part?.reason).toContain('补框')
    expect(v2LocalIssues(draft)).toEqual([])
    const updated = updateQuestionPart(draft, 'q1', 'manual-p1', {
      rect: [-1, 120.125, 1001, 400.457], role: 'continuation', reason: '拆出底部续题，保留原块追溯', replaces_block_ids: ['atom'],
    })
    expect(updated.manual_regions[0]).toEqual({
      manual_id: 'manual-p1', page_no: 2, rect: [0, 120.13, 1000, 400.46], owner_type: 'question', owner_key: 'q1',
      question_key: 'q1', role: 'continuation', reason: '拆出底部续题，保留原块追溯', replaces_block_ids: ['atom'],
    })
    expect(v2LocalIssues(updated)).toEqual([])
    expect(updated.questions[0]?.parts[0]?.part_id).toBe('q1p1')
  })

  it('已有手工共享框再次修改更新根清单，不留不同的旧副本', () => {
    const draft = sharedDraft()
    draft.manual_regions = [{ manual_id: 'm1p1', owner_type: 'shared_material', owner_key: 'm1', question_key: 'q1', page_no: 1, rect: [10, 10, 800, 80], role: 'material', reason: '原理由', replaces_block_ids: ['m'] }]
    const updated = updateSharedPart(draft, 'm1', 'm1p1', { rect: [0, 0, 850, 90], reason: '重新核对共享边界' })
    expect(updated.manual_regions[0]?.rect).toEqual([0, 0, 850, 90])
    expect(updated.manual_regions[0]?.reason).toBe('重新核对共享边界')
    expect(updated.questions.every((q) => q.parts.find((p) => p.material_key === 'm1')?.rect.join() === '0,0,850,90')).toBe(true)
  })

  it('答案和解析分别保存，linked 必须有匹配角色，移除答案不改解析', () => {
    const draft = v2DraftFromDetail(regionV2Detail({ questions: [v2Question({
      answer_status: 'linked', solution_status: 'linked',
      parts: [v2Part(), v2Part({ part_id: 'ans', role: 'answer', block_ids: ['ans'] }), v2Part({ part_id: 'sol', role: 'solution', block_ids: ['sol'] })],
    })] }))
    expect(() => setQuestionStatus(draft, 'q1', 'answer_status', 'not_selected')).toThrow('先移除')
    const removed = deletePart(draft, 'q1', 'ans', '本轮只选题干和解析，不选答案')
    const updated = setQuestionStatus(removed, 'q1', 'answer_status', 'not_selected')
    expect(updated.questions[0]?.answer_status).toBe('not_selected')
    expect(updated.questions[0]?.solution_status).toBe('linked')
    expect(updated.questions[0]?.parts.map((p) => p.role)).toEqual(['question', 'solution'])
    expect(() => setQuestionStatus(updated, 'q1', 'answer_status', 'linked')).toThrow('答案片段')
    const unresolved = setQuestionStatus(updated, 'q1', 'answer_status', 'unresolved')
    expect(unresolved.questions[0]?.answer_status).toBe('unresolved')
  })

  it('片段角色和顺序调整带人工理由，不重排到页码顺序', () => {
    const draft = v2DraftFromDetail(regionV2Detail({ questions: [v2Question({ parts: [v2Part(), v2Part({ part_id: 'last', page_no: 2, block_ids: ['b2'] })] })] }))
    expect(movePart(draft, 'q1', 'last', -1, '').questions[0]?.parts[0]?.reason).toContain('重排')
    const moved = movePart(draft, 'q1', 'last', -1, '第二页材料先读')
    const updated = updateQuestionPart(moved, 'q1', 'last', { role: 'solution', reason: '此段为解析' })
    expect(updated.questions[0]?.parts.map((p) => p.part_id)).toEqual(['last', 'q1p1'])
    expect(updated.questions[0]?.solution_status).toBe('linked')
    expect(updated.questions[0]?.parts[0]?.source).toBe('manual_override')
  })

  it('拆开一个跨题原块生成两个有理由的手工范围，仍引用原块', () => {
    const draft = v2DraftFromDetail(regionV2Detail({ questions: [v2Question({ parts: [v2Part({ rect: [100, 100, 700, 300], block_ids: ['atom'] })] })] }))
    const split = splitQuestion(draft, 'q1', 'q1p1', '一个 OCR 块包含两题，按中线拆开')
    expect(split.questions).toHaveLength(2)
    expect(split.questions[0]?.parts[0]?.part_id).toBe('q1p1')
    expect(split.questions.map((q) => q.parts[0]?.rect)).toEqual([[100, 100, 700, 200], [100, 200, 700, 300]])
    expect(split.manual_regions).toHaveLength(2)
    expect(split.manual_regions.every((r) => r.replaces_block_ids?.includes('atom') && r.reason)).toBe(true)
    expect(new Set(split.manual_regions.map((r) => r.manual_id)).size).toBe(2)
  })

  it('合题同步共享引用和原块覆盖，删题与新建可继续操作', () => {
    const merged = mergeQuestion(sharedDraft(), 'q1', '原来误拆成两题')
    expect(merged.questions).toHaveLength(1)
    expect(merged.questions[0]?.parts.filter((p) => p.role === 'material')).toHaveLength(1)
    expect(merged.shared_materials[0]?.question_keys).toEqual(['q1'])
    expect(merged.block_overrides).toEqual(expect.arrayContaining([expect.objectContaining({ block_id: 'b2', owner_type: 'question', owner_key: 'q1', reason: '原来误拆成两题' })]))
    const added = addQuestion(merged)
    expect(added.questions).toHaveLength(2)
    const deleted = deleteQuestion(added, 'q1', '误收的题目，排除专属块')
    expect(deleted.questions).toHaveLength(1)
    expect(deleted.block_overrides).toEqual(expect.arrayContaining([expect.objectContaining({ block_id: 'b1', suppressed: true, reason: '误收的题目，排除专属块' })]))
  })

  it('块排除理由可空，reviewed 不移除服务端硬错误', () => {
    const draft = v2DraftFromDetail(regionV2Detail({ questions: [v2Question({ reviewed: true, valid: false, errors: ['exclusive_pollution'] })] }))
    const excluded = upsertBlockOverride(draft, { block_id: 'b1', suppressed: true, reason: '' })
    expect(v2LocalIssues(excluded).some((issue) => issue.includes('b1') && issue.includes('理由'))).toBe(false)
    expect(excluded.questions[0]?.errors).toEqual(['exclusive_pollution'])
    expect(excluded.questions[0]?.valid).toBe(false)
  })

  it('共享新增、排序和删除都同步全部引用，根手工清单顺序跟随 canonical', () => {
    let draft = addManualPart(sharedDraft(), 'shared_material', 'm1', 2)
    draft = updateSharedPart(draft, 'm1', 'm1p1', { reason: '按完整材料重新核对第一页' })
    draft = updateSharedPart(draft, 'm1', 'manual-p1', { reason: '补入第二页材料' })
    const moved = moveSharedPart(draft, 'm1', 'manual-p1', -1, '先阅读补充材料')
    expect(moved.shared_materials[0]?.parts.map((part) => part.part_id)).toEqual(['manual-p1', 'm1p1'])
    expect(moved.manual_regions.map((part) => part.manual_id)).toEqual(['manual-p1', 'm1p1'])
    expect(moved.questions.every((q) => q.parts.filter((p) => p.material_key === 'm1').map((p) => p.part_id).join() === 'manual-p1,m1p1')).toBe(true)
    const removed = deleteSharedPart(moved, 'm1', 'manual-p1', '补充材料不是本题所需，移除')
    expect(removed.shared_materials[0]?.parts.map((p) => p.part_id)).toEqual(['m1p1'])
    expect(removed.manual_regions.some((r) => r.manual_id === 'manual-p1')).toBe(false)
    expect(removed.questions.every((q) => q.parts.filter((p) => p.material_key === 'm1').length === 1)).toBe(true)
  })
})
