import { describe, expect, it } from 'vitest'

import {
  draftFromRegions,
  regionsFromDraft,
  requiredWarnings,
  warningsToAccept,
} from '@/features/imports/crop-review/regionDraft'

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
