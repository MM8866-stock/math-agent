import { describe, expect, it } from 'vitest'

import { getZjwSourceQuestionId } from '@/app/review/_utils/zjwSource'

describe('getZjwSourceQuestionId', () => {
  it('returns source_question_id from draft binding detail', () => {
    expect(getZjwSourceQuestionId({ binding_detail: { source_question_id: ' source-question-001 ' } })).toBe('source-question-001')
  })

  it('returns null when draft has no stable ZJW source binding', () => {
    expect(getZjwSourceQuestionId({ binding_detail: { text_sim: 0.95 } })).toBeNull()
    expect(getZjwSourceQuestionId({ binding_detail: null })).toBeNull()
    expect(getZjwSourceQuestionId(null)).toBeNull()
  })
})
