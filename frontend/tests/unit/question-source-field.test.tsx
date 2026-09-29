// 模块职责：前端自动化测试（frontend/tests/unit/question-source-field.test.tsx）。

import { useState } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { QuestionSourceField } from '@/features/reviews/QuestionSourceField'

/** 含两段行内公式的题干：只读时必须是渲染结果，编辑时才允许看到 $ 源码。 */
const MATH_STEM = String.raw`已知 $\frac{1}{2}$ 与 $x^{2}$ 的大小关系，它们互为倒数．`

/** 受控容器：和审核编辑区一致，值由外部回传，输入框内容随之上屏。 */
function Controlled({
  initialValue = MATH_STEM,
  onChange,
  disabled = false,
}: {
  initialValue?: string
  onChange?: (next: string) => void
  disabled?: boolean
}) {
  const [value, setValue] = useState(initialValue)
  return (
    <QuestionSourceField
      label="题干"
      value={value}
      onChange={(next) => {
        onChange?.(next)
        setValue(next)
      }}
      disabled={disabled}
      rows={7}
      placeholder="暂无题干"
    />
  )
}

describe('QuestionSourceField', () => {
  it('默认只渲染内容：页面上没有这个字段的 textarea', () => {
    const { container } = render(<Controlled />)

    expect(container.querySelectorAll('.katex')).toHaveLength(2)
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    // 字段名与只读容器关联：getByLabelText 仍能拿到这个字段的内容。
    expect(screen.getByLabelText('题干')).toHaveTextContent('已知')
    expect(screen.getByLabelText('题干')).toHaveTextContent('它们互为倒数．')
  })

  it('点「编辑源码」进入编辑态：textarea 是含 $ 的原始源码，改动回调当前值', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<Controlled onChange={onChange} />)

    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))

    const field = screen.getByLabelText('题干')
    expect(field.tagName).toBe('TEXTAREA')
    expect(field).toHaveValue(MATH_STEM)
    expect(field).toHaveAttribute('rows', '7')
    // 编辑态自动聚焦，光标直接落在源码里。
    expect(field).toHaveFocus()
    // 编辑态没有只读渲染残留，字段名只对应这一个控件。
    expect(screen.queryAllByLabelText('题干')).toHaveLength(1)

    await user.type(field, '已改')
    expect(field).toHaveValue(`${MATH_STEM}已改`)
    expect(onChange).toHaveBeenLastCalledWith(`${MATH_STEM}已改`)
  })

  it('点「只看渲染」收起源码回到只读，textarea 消失', async () => {
    const user = userEvent.setup()
    render(<Controlled />)

    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    expect(screen.getByRole('textbox')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '收起题干源码' }))

    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.getByLabelText('题干')).toHaveTextContent('它们互为倒数．')
  })

  it('空值显示 placeholder，空值也能进入编辑态', async () => {
    const user = userEvent.setup()
    render(<Controlled initialValue="" />)

    expect(screen.getByLabelText('题干')).toHaveTextContent('暂无题干')
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '编辑题干源码' }))
    expect(screen.getByLabelText('题干')).toHaveValue('')
  })

  it('disabled 时按钮不可用，也进不了编辑态', async () => {
    const user = userEvent.setup()
    render(<Controlled disabled />)

    const toggle = screen.getByRole('button', { name: '编辑题干源码' })
    expect(toggle).toBeDisabled()

    await user.click(toggle)
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.getByLabelText('题干')).toHaveTextContent('它们互为倒数．')
  })
})
