// 模块职责：前端自动化测试（frontend/tests/unit/AppShell.test.tsx）。

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { AppShell } from '@/components/AppShell'


describe('AppShell', () => {
  it('shows five console entries to administrators', () => {
    render(
      <AppShell user={{ role: 'admin' }}>
        <div>控制台内容</div>
      </AppShell>,
    )

    expect(screen.getByRole('link', { name: '导入中心' })).toBeVisible()
    expect(screen.getByRole('link', { name: '试卷库' })).toBeVisible()
    expect(screen.getByRole('link', { name: '题目库' })).toBeVisible()
    expect(screen.getByRole('link', { name: '审核中心' })).toBeVisible()
    expect(screen.getByRole('link', { name: '系统设置' })).toBeVisible()
    expect(screen.getByText('控制台内容')).toBeVisible()
  })

  it('hides settings from regular users', () => {
    render(
      <AppShell user={{ role: 'user' }}>
        <div>控制台内容</div>
      </AppShell>,
    )

    expect(screen.queryByRole('link', { name: '系统设置' })).not.toBeInTheDocument()
  })
})
