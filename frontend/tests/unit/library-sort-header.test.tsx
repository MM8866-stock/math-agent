// 模块职责：两库排序字段按钮单元测试（frontend/tests/unit/library-sort-header.test.tsx）。

import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { LibrarySortHeader } from '@/components/LibrarySortHeader'
import type { LibrarySort } from '@/lib/view-models/library'


const createdAtDesc: LibrarySort = { sort_by: 'created_at', sort_order: 'desc' }

/** 渲染单个字段按钮；默认入库时间降序、可交互。 */
function renderHeader(field: 'name' | 'created_at', value: LibrarySort = createdAtDesc, disabled = false) {
  const onChange = vi.fn()
  render(<LibrarySortHeader field={field} value={value} disabled={disabled} onChange={onChange} />)
  return { onChange }
}

describe('LibrarySortHeader', () => {
  it('labels the two fields with their Chinese names', () => {
    renderHeader('name')
    expect(screen.getByRole('button', { name: /名称/ })).toBeVisible()
  })

  it('announces the active field direction and the next direction', () => {
    renderHeader('created_at')

    const button = screen.getByRole('button', { name: /入库时间/ })
    expect(button.getAttribute('aria-label')).toMatch(/当前降序/)
    expect(button.getAttribute('aria-label')).toMatch(/点击按升序排序/)
  })

  it('marks an inactive field as unsorted and offers its default direction', () => {
    renderHeader('name', createdAtDesc)

    const button = screen.getByRole('button', { name: /名称/ })
    expect(button.getAttribute('aria-label')).toMatch(/当前未按此字段排序/)
    // 切到名称的默认方向是升序。
    expect(button.getAttribute('aria-label')).toMatch(/点击按升序排序/)
  })

  it('defaults to descending when switching to the entry-time field', () => {
    renderHeader('created_at', { sort_by: 'name', sort_order: 'asc' })

    const button = screen.getByRole('button', { name: /入库时间/ })
    expect(button.getAttribute('aria-label')).toMatch(/当前未按此字段排序/)
    expect(button.getAttribute('aria-label')).toMatch(/点击按降序排序/)
  })

  it('flips the direction when the active field is clicked again', async () => {
    const user = userEvent.setup()
    const { onChange } = renderHeader('created_at', { sort_by: 'created_at', sort_order: 'asc' })

    await user.click(screen.getByRole('button', { name: /入库时间/ }))

    expect(onChange).toHaveBeenCalledWith({ sort_by: 'created_at', sort_order: 'desc' })
  })

  it('emits the field with its default direction when an inactive field is clicked', async () => {
    const user = userEvent.setup()
    const { onChange } = renderHeader('name', createdAtDesc)

    await user.click(screen.getByRole('button', { name: /名称/ }))

    expect(onChange).toHaveBeenCalledWith({ sort_by: 'name', sort_order: 'asc' })
  })

  it('is activatable from the keyboard with Enter and Space', async () => {
    const user = userEvent.setup()
    const { onChange } = renderHeader('name', createdAtDesc)

    const button = screen.getByRole('button', { name: /名称/ })
    button.focus()
    await user.keyboard('{Enter}')
    expect(onChange).toHaveBeenCalledWith({ sort_by: 'name', sort_order: 'asc' })

    await user.keyboard(' ')
    expect(onChange).toHaveBeenCalledTimes(2)
  })

  it('does not emit changes while disabled', () => {
    const { onChange } = renderHeader('name', createdAtDesc, true)

    const button = screen.getByRole('button', { name: /名称/ })
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(onChange).not.toHaveBeenCalled()
  })

  it('keeps the field name readable when the direction is unknown to a screen reader', () => {
    renderHeader('created_at', createdAtDesc)

    // 方向箭头是纯装饰，不能污染可访问名。
    const button = screen.getByRole('button', { name: /入库时间/ })
    expect(button.querySelector('[aria-hidden="true"]')).not.toBeNull()
  })
})
