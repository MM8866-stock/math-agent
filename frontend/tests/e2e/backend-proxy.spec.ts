// 模块职责：前端自动化测试（frontend/tests/e2e/backend-proxy.spec.ts）。

import { expect, test } from '@playwright/test'


const backendE2EEnabled = process.env.E2E_START_BACKEND === '1'

test.describe('隔离后端端到端链路', () => {
  test.skip(!backendE2EEnabled, '需要显式设置 E2E_START_BACKEND=1')

  test('前端同源代理访问已迁移的隔离后端', async ({ page, request }) => {
    const health = await request.get('/api/v1/health')
    expect(health.status()).toBe(200)
    expect(await health.json()).toEqual({ status: 'ok' })

    const imports = await request.get('/api/v1/imports')
    expect(imports.status()).toBe(200)
    await expect(imports.json()).resolves.toMatchObject({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
    })

    await page.goto('/imports')
    await expect(page.getByRole('heading', { name: '导入中心' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '还没有导入任务' })).toBeVisible()
  })
})
