import { render, screen, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { usePathname } from 'next/navigation'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import SettingsLayout from '@/app/settings/layout'
import ModelSettingsPage from '@/app/settings/models/page'
import SettingsPage from '@/app/settings/page'
import { SettingsNavigation } from '@/features/settings/SettingsNavigation'
import { useCurrentUser } from '@/lib/auth/useCurrentUser'
import { server } from '../msw/server'


vi.mock('next/navigation', () => ({ usePathname: vi.fn() }))
vi.mock('@/lib/auth/useCurrentUser', () => ({ useCurrentUser: vi.fn() }))

const BASE = 'http://localhost:3000/api/v1'
const routes = [
  { path: '/settings', label: '审核策略', Page: SettingsPage },
  { path: '/settings/models', label: '模型服务', Page: ModelSettingsPage },
]

beforeEach(() => {
  vi.mocked(useCurrentUser).mockReturnValue({ role: 'admin' })
  server.use(
    http.get(`${BASE}/settings/review-policy`, () => HttpResponse.json({
      version: 1,
      auto_approve_enabled: true,
      auto_approve_min_confidence: 0.99,
      provisional_min_confidence: 0.95,
      random_sample_rate: 0.05,
      similar_candidate_threshold: 0.92,
      auto_duplicate_threshold: 0.98,
    })),
    http.get(`${BASE}/settings/model-providers`, () => HttpResponse.json([])),
    http.get(`${BASE}/settings/model-bindings`, () => HttpResponse.json([])),
    http.get(`${BASE}/settings/model-bindings/llm`, () => HttpResponse.json([])),
    http.get(`${BASE}/settings/mineru-status`, () => HttpResponse.json({
      purpose: 'mineru_ocr', read_only: true, source: 'deployment',
      configured: false, status: 'not_configured',
    })),
  )
})

describe('系统设置同级导航', () => {
  it.each(routes)('$path 使用同一组分类入口并标记当前页面', async ({ path, label, Page }) => {
    vi.mocked(usePathname).mockReturnValue(path)
    const { container } = render(<SettingsLayout><Page /></SettingsLayout>)

    expect(await screen.findByRole('heading', { level: 2, name: label })).toBeVisible()
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.getByRole('heading', { level: 1, name: '系统设置' })).toBeVisible()
    expect(screen.getAllByRole('main')).toHaveLength(1)
    expect(container.querySelector('main main')).toBeNull()

    const navigation = screen.getByRole('navigation', { name: '系统设置分类' })
    expect(within(navigation).getAllByRole('link')).toHaveLength(2)
    for (const route of routes) {
      const link = within(navigation).getByRole('link', { name: route.label })
      expect(link).toHaveAttribute('href', route.path)
      if (route.path === path) expect(link).toHaveAttribute('aria-current', 'page')
      else expect(link).not.toHaveAttribute('aria-current')
    }
  })

  it('路由切换后更新高亮，模型服务子路径仍属于模型服务', () => {
    vi.mocked(usePathname).mockReturnValue('/settings')
    const { rerender } = render(<SettingsNavigation />)
    expect(screen.getByRole('link', { name: '审核策略' })).toHaveAttribute('aria-current', 'page')

    vi.mocked(usePathname).mockReturnValue('/settings/models')
    rerender(<SettingsNavigation />)
    expect(screen.getByRole('link', { name: '审核策略' })).not.toHaveAttribute('aria-current')
    expect(screen.getByRole('link', { name: '模型服务' })).toHaveAttribute('aria-current', 'page')

    vi.mocked(usePathname).mockReturnValue('/settings/models/details')
    rerender(<SettingsNavigation />)
    expect(screen.getByRole('link', { name: '模型服务' })).toHaveAttribute('aria-current', 'page')
  })

  it.each(routes)('普通用户直接访问 $path 仍然无权访问且不加载设置', ({ path, Page }) => {
    vi.mocked(usePathname).mockReturnValue(path)
    vi.mocked(useCurrentUser).mockReturnValue({ role: 'user' })
    // 未匹配的设置请求会由全局 MSW 配置报错。
    server.resetHandlers()
    render(<SettingsLayout><Page /></SettingsLayout>)

    expect(screen.getByRole('heading', { level: 2, name: '无权访问' })).toBeVisible()
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.queryByRole('navigation', { name: '系统设置分类' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
  })
})
