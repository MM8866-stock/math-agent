import { describe, expect, it } from 'vitest'

import {
  createExamDraft, createScoreRow, createStudentDraft, createTaskDraft, validateExamDraft,
  validateStudentDraft, validateTaskDraft,
} from '@/features/learning/EditorValidation'
import { exampleProfile } from '@/features/learning/demo'

describe('学情录入表单', () => {
  it('新建档案去除空白，必须输入姓名和有效目标得分率', () => {
    const draft = createStudentDraft()
    expect(validateStudentDraft(draft).ok).toBe(false)
    expect(validateStudentDraft({ ...draft, name: '林同学', target_rate: '100.01' }).ok).toBe(false)
    expect(validateStudentDraft({ ...draft, name: ' 林同学 ', target_rate: '88.25' })).toEqual({
      ok: true, data: { name: '林同学', target_rate: 88.25, school: null, class_name: null, term: null },
    })
  })

  it('成绩编辑保留试卷关联和排名，提交不夹带只读字段或表单状态', () => {
    const original = { ...exampleProfile().exams[0], paper_id: 'paper-id', paper_title: '联考试卷' }
    const draft = createExamDraft(original)
    const { id, version, paper_title, ...input } = original
    expect([id, version, paper_title]).toEqual(['期中考试', 1, '联考试卷'])
    expect(validateExamDraft(draft)).toEqual({ ok: true, data: input })
    draft.scores[0].score = '0'
    draft.scores[1].score = ''
    const updated = validateExamDraft(draft)
    expect(updated.ok && updated.data.scores.slice(0, 2).map(row => row.score)).toEqual([0, null])
  })

  it('拒绝重复科目、超出人数的单科排名、超满分和无效日期', () => {
    const draft = createExamDraft()
    draft.name = '阶段测验'
    draft.class_size = '45'
    draft.exam_date = '2026-02-29'
    draft.scores[0].class_rank = '46'
    draft.scores[0].score = '120.01'
    draft.scores.push(createScoreRow('row-1', { subject: ' 数学 ' }))
    const result = validateExamDraft(draft)
    expect(result).toMatchObject({ ok: false, count: 4 })
  })

  it('复查题量必须有效，从已复查改回进行中不会提交过期的复查结果', () => {
    const draft = createTaskDraft()
    draft.title = '订正错题'
    draft.status = 'verified'
    draft.review_correct = '3'
    draft.review_total = '2'
    expect(validateTaskDraft(draft).ok).toBe(false)
    draft.review_correct = '0'
    expect(validateTaskDraft(draft)).toMatchObject({ ok: true, data: { review_correct: 0, review_total: 2 } })
    draft.status = 'pending'
    expect(validateTaskDraft(draft)).toMatchObject({ ok: true, data: { review_correct: null, review_total: null } })
  })
})
