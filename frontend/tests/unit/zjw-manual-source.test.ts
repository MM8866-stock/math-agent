import { describe, expect, it } from 'vitest'

import { manualFigureRolesPending, manualSourceCandidate } from '@/features/reviews/sourceReview'

const zjw = { split_evidence: { source_type: 'zjw_question', pipeline_version: 'zjw-question-llm-v1', recognition_failure: { schema: 'zjw-question-response-v1' } } }
const pdf = { split_evidence: { source_type: 'pdf_manual' } }
const asset = { artifact_id: 'asset-1', path: 'figure.png' }

describe('组卷网待补录的来源与配图角色', () => {
  it('只认明确失败版本，不把正常组卷网或未知版本当人工完成', () => {
    expect(manualSourceCandidate(zjw)).toBe(true)
    expect(manualSourceCandidate(pdf)).toBe(true)
    expect(manualSourceCandidate({ split_evidence: { source_type: 'zjw_question' } })).toBe(false)
    expect(manualSourceCandidate({ split_evidence: { ...zjw.split_evidence, recognition_failure: { schema: 'future-unknown' } } })).toBe(false)
  })

  it('原图存在不等于角色已确认；空/未分类图必须逐图选择', () => {
    expect(manualFigureRolesPending(zjw, [{ ...asset, role: null }])).toBe(true)
    expect(manualFigureRolesPending(zjw, [asset])).toBe(true)
    expect(manualFigureRolesPending(zjw, [{ ...asset, role: 'stem' }, { ...asset, role: null }])).toBe(true)
    expect(manualFigureRolesPending(zjw, [{ ...asset, role: 'stem' }, { ...asset, role: 'solution' }])).toBe(false)
    expect(manualFigureRolesPending(zjw, [])).toBe(false)
    // 不借新组卷网合同改变先前 PDF 和正常来源的批准规则。
    expect(manualFigureRolesPending(pdf, [asset])).toBe(false)
  })
})
