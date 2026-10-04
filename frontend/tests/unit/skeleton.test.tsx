// 模块职责：通用骨架屏组件测试（frontend/tests/unit/skeleton.test.tsx）。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { CardGridSkeleton, DetailSkeleton, Skeleton, TableSkeleton } from '@/components/Skeleton'

describe('Skeleton components', () => {
  it('renders basic Skeleton with custom className', () => {
    const { container } = render(<Skeleton className="h-6 w-32" />)
    const el = container.firstElementChild
    expect(el).toHaveClass('animate-pulse', 'h-6', 'w-32')
  })

  it('renders CardGridSkeleton with default count and custom aria-label', () => {
    render(<CardGridSkeleton aria-label="加载中试卷" count={3} />)
    const region = screen.getByLabelText('加载中试卷')
    expect(region).toBeInTheDocument()
    expect(region.children.length).toBe(3)
  })

  it('renders TableSkeleton with specified rows', () => {
    render(<TableSkeleton aria-label="加载中任务" rows={4} />)
    const region = screen.getByLabelText('加载中任务')
    expect(region).toBeInTheDocument()
    const rows = region.querySelectorAll('.divide-y > div')
    expect(rows.length).toBe(4)
  })

  it('renders DetailSkeleton properly', () => {
    render(<DetailSkeleton aria-label="加载中详情" />)
    const region = screen.getByLabelText('加载中详情')
    expect(region).toBeInTheDocument()
  })
})
