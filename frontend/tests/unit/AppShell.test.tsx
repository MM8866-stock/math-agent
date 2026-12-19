// 模块职责：前端自动化测试（frontend/tests/unit/AppShell.test.tsx）。

import { act, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AppShell } from '@/components/AppShell'
import * as importsApi from '@/lib/api/imports'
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
    expect(screen.getByRole('link', { name: '查重与归并' })).toBeVisible()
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
    expect(screen.queryByRole('link', { name: '查重与归并' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '难度校准' })).not.toBeInTheDocument()
    expect(screen.queryByText('系统管理')).not.toBeInTheDocument()
  })
})

describe('AppShell workbench counts throttling', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    window.history.replaceState(null, '', '/')
  })

  it('throttles route and visibility refreshes within 30s but allows forced event refreshes and post-cooldown refreshes', async () => {
    let now = 1_700_000_000_000
    vi.spyOn(Date, 'now').mockImplementation(() => now)
    const getCountsSpy = vi.spyOn(importsApi, 'getWorkbenchCounts').mockResolvedValue({
      import_attention_count: 2,
      awaiting_crop_jobs: 1,
      failed_jobs: 1,
      active_jobs: 0,
      review_actionable_papers: 3,
    })

    window.history.replaceState(null, '', '/imports')
    renderWithAuth(
      <AppShell>
        <div>控制台内容</div>
      </AppShell>,
      testAdministrator,
    )

    // 1. 首次挂载拉取 1 次
    await waitFor(() => expect(getCountsSpy).toHaveBeenCalledTimes(1))

    // 2. 30 秒内切换路由与切回 visible 不重复请求
    now += 10_000
    await act(async () => {
      window.history.replaceState(null, '', '/reviews')
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(getCountsSpy).toHaveBeenCalledTimes(1)

    // 3. 30 秒内派发业务变更事件立即强制刷新
    now += 5_000
    await act(async () => {
      window.dispatchEvent(new Event('mathagent:workbench-counts-changed'))
    })
    await waitFor(() => expect(getCountsSpy).toHaveBeenCalledTimes(2))

    // 4. 超过 30 秒后切页和切回 visible 会再次拉取
    now += 31_000
    await act(async () => {
      window.history.replaceState(null, '', '/questions')
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    await waitFor(() => expect(getCountsSpy).toHaveBeenCalledTimes(3))

    now += 31_000
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => expect(getCountsSpy).toHaveBeenCalledTimes(4))
  })
})
