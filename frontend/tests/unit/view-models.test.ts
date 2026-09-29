// 模块职责：前端自动化测试（frontend/tests/unit/view-models.test.ts）。

import { describe, expect, it, vi } from 'vitest'

import { toErrorView } from '@/lib/view-models/errors'
import { toPaperView } from '@/lib/view-models/papers'
import { toQuestionView } from '@/lib/view-models/questions'
import { toStatusView } from '@/lib/view-models/status'


describe('Chinese view model mappings', () => {
  it.each([
    ['active', '已入库'],
    ['provisional', '建议复核'],
    ['review_required', '必须审核'],
    ['duplicate', '已判定重复'],
    ['cancelled', '已取消'],
    ['succeeded', '已完成'],
    ['success', '成功'],
  ])('maps %s to Chinese UI text', (status, label) => {
    expect(toStatusView(status).label).toBe(label)
  })

  it('maps unknown statuses to a neutral observable fallback', () => {
    const warning = vi.spyOn(console, 'warn').mockImplementation(() => undefined)

    expect(toStatusView('future_status')).toEqual({ label: '状态未知', tone: 'neutral' })
    expect(warning).toHaveBeenCalledWith('Unknown UI status:', 'future_status')
  })

  it('never exposes source_order as a user label', () => {
    const view = toQuestionView({
      id: '3f0c2257-7c50-4c46-b42e-05e8cb54544e',
      question_number: 10231,
      question_type: 'choice',
      stem_text: '已知集合 A，求集合 A 的补集。',
      quality_status: 'active',
      subject: 'math',
      stage: 'high_school',
      grade: 'grade_10',
      difficulty_score: null,
      difficulty_label: null,
      paper_count: 2,
      version: 1,
      created_at: '2026-07-12T00:00:00Z',
      updated_at: '2026-07-12T00:00:00Z',
    })

    expect(JSON.stringify(view)).not.toContain('source_order')
    expect(view.title).toBe('题目详情')
    expect(view.numberLabel).toBe('题目编号 10231')
  })

  it('shows only available paper source fields', () => {
    const view = toPaperView({
      id: 'paper-1',
      paper_title: '徐汇期末数学卷',
      source_provider: 'zjw',
      subject: 'math',
      stage: null,
      grade: null,
      semester: null,
      exam_year: 2026,
      region: '徐汇',
      exam_type: '期末',
      source_citation: '2026年徐汇期末',
      question_count: 20,
      current_result_job_id: null,
      version: 1,
      created_at: '2026-07-12T00:00:00Z',
      updated_at: '2026-07-12T00:00:00Z',
    })

    expect(view.sourceLabel).toBe('2026年 · 徐汇 · 期末')
  })

  it('maps API codes to actionable Chinese errors without exposing the code', () => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code: 'VERSION_CONFLICT',
            message: 'Question version conflict',
            request_id: 'request-1',
          },
        },
      },
    })

    expect(view.message).toBe('数据已被其他操作更新，请刷新后重试。')
    expect(JSON.stringify(view)).not.toContain('VERSION_CONFLICT')
  })

  it('explains that imports require an active embedding model', () => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code: 'MODEL_NOT_CONFIGURED',
            message: 'Active question embedding binding is required',
          },
        },
      },
    })

    expect(view.message).toBe('尚未配置题目向量模型，请先在模型设置中完成配置。')
    expect(view.conflict).toBe(false)
  })

  it('explains that a quarantined embedding namespace is temporarily unavailable', () => {
    const view = toErrorView({
      response: {
        data: {
          error: {
            code: 'EMBEDDING_NAMESPACE_QUARANTINED',
            message: 'Embedding namespace is quarantined',
          },
        },
      },
    })

    expect(view.message).toBe(
      '当前题目向量正在修复，检索和新导入暂不可用，请稍后重试。',
    )
  })
})
