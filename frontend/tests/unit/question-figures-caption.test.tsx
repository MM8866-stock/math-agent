// 模块职责：前端自动化测试（frontend/tests/unit/question-figures-caption.test.tsx）。

import { screen } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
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
    // 不传尺寸时沿用题库详情页的默认高度，审核预览的小尺寸不影响其他页面。
    expect(screen.getByRole('img', { name: '题图 1' })).toHaveClass('max-h-96')
  })
})
