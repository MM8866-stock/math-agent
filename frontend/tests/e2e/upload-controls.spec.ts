import { expect, test } from '@playwright/test'

test('home page routes into import and review areas', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '题库导入与审核中心' })).toBeVisible()
  await expect(page.getByRole('link', { name: '进入 MinerU 解析' })).toBeVisible()
  await expect(page.getByRole('link', { name: '进入审核页' })).toBeVisible()
})
