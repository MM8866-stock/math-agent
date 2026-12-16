// 模块职责：前端自动化测试（frontend/tests/unit/AppShell.test.tsx）。

import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { AppShell } from '@/components/AppShell'
import { renderWithAuth, testAdministrator, testRegularUser } from '../helpers/authenticated-component-fixture'


describe('AppShell', () => {
  it('shows five console entries to administrators', () => {
    renderWithAuth(
      <AppShell>
        <div>控制台内容</div>
      </AppShell>,
      testAdministrator,
    )

    expect(screen.getByRole('link', { name: '导入中心' })).toBeVisible()
    expect(screen.getByRole('link', { name: '审核中心' })).toBeVisible()
    expect(screen.getByRole('link', { name: '试卷库' })).toBeVisible()
    expect(screen.getByRole('link', { name: '题目库' })).toBeVisible()
    expect(screen.getByRole('link', { name: '智能组卷' })).toBeVisible()
    expect(screen.getByRole('link', { name: '系统设置' })).toBeVisible()
    expect(screen.queryByRole('link', { name: '难度校准' })).not.toBeInTheDocument()
    expect(screen.getByText('采集与审核')).toBeInTheDocument()
    expect(screen.getByText('题库资产')).toBeInTheDocument()
    expect(screen.getByText('系统管理')).toBeInTheDocument()
    expect(screen.getByText('控制台内容')).toBeVisible()
  })

  it('hides settings and experimental calibration from regular users', () => {
    renderWithAuth(
      <AppShell>
        <div>控制台内容</div>
      </AppShell>,
      testRegularUser,
    )

    expect(screen.queryByRole('link', { name: '系统设置' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '难度校准' })).not.toBeInTheDocument()
    expect(screen.queryByText('系统管理')).not.toBeInTheDocument()
  })
})
