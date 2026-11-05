// 模块职责：审核中心键盘快捷键单元测试（frontend/tests/unit/review-keyboard-shortcuts.test.tsx）。

import { fireEvent, screen } from '@testing-library/react'
import { renderAsAdministrator as render } from '../helpers/authenticated-component-fixture'
import { describe, expect, it } from 'vitest'

import { ReviewWorkbench } from '@/features/reviews/ReviewWorkbench'

describe('ReviewWorkbench keyboard shortcuts', () => {
  it('opens and closes keyboard shortcuts modal via ? and Escape', async () => {
    render(<ReviewWorkbench />)

    // 点击顶部快捷键按钮打开模态框
    const helpButton = screen.getByRole('button', { name: '快捷键帮助' })
    expect(helpButton).toBeInTheDocument()

    fireEvent.click(helpButton)
    expect(screen.getByRole('dialog', { name: '审核中心键盘快捷键' })).toBeInTheDocument()
    expect(screen.getByText('下一道题')).toBeInTheDocument()

    // 按 Escape 关闭
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: '审核中心键盘快捷键' })).not.toBeInTheDocument()

    // 按 ? 重新打开
    fireEvent.keyDown(window, { key: '?' })
    expect(screen.getByRole('dialog', { name: '审核中心键盘快捷键' })).toBeInTheDocument()
  })
})
