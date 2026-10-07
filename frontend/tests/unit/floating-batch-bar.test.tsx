// 模块职责：通用多选悬浮吸底操作栏组件测试（frontend/tests/unit/floating-batch-bar.test.tsx）。

import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { FloatingBatchBar } from '@/components/FloatingBatchBar'

describe('FloatingBatchBar', () => {
  it('does not render when selectedCount is 0', () => {
    const { container } = render(
      <FloatingBatchBar selectedCount={0} onClearSelection={vi.fn()} />
    )
    expect(container.firstChild).toBeNull()
  })

  it('renders correctly when selectedCount > 0 and handles clear selection', () => {
    const onClear = vi.fn()
    render(
      <FloatingBatchBar selectedCount={3} itemLabel="道题目" onClearSelection={onClear}>
        <button type="button">批量导出</button>
      </FloatingBatchBar>
    )

    expect(screen.getByLabelText('批量悬浮操作栏')).toBeInTheDocument()
    expect(screen.getByText('3')).toBeInTheDocument()
    expect(screen.getByText('批量导出')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '取消选择' }))
    expect(onClear).toHaveBeenCalledTimes(1)
  })

  it('clears selection when Escape key is pressed', () => {
    const onClear = vi.fn()
    render(<FloatingBatchBar selectedCount={2} onClearSelection={onClear} />)

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClear).toHaveBeenCalledTimes(1)
  })
})
