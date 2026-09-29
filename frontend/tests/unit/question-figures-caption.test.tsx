// 模块职责：前端自动化测试（frontend/tests/unit/question-figures-caption.test.tsx）。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { QuestionFigures } from '@/components/QuestionContent'

describe('题图标题', () => {
  it('受控配图 URL 只作为标题的排障信息，不出现在可见文本里', () => {
    const path = '/api/v1/imports/job-1/question-source-bundles/q0001/figures/f1'

    render(
      <QuestionFigures
        value={[{ artifact_id: 'a1', path }]}
        resolveUrl={() => 'blob:question-figure'}
      />,
    )

    expect(screen.getByText('题图 1')).toBeVisible()
    expect(screen.queryByText(path)).toBeNull()
  })
})
