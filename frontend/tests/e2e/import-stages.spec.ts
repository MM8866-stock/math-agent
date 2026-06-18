import { expect, test } from '@playwright/test'

test('home page separates import and review areas', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '题库导入与审核中心' })).toBeVisible()
  await expect(page.getByText('导入区')).toBeVisible()
  await expect(page.getByText('审核区')).toBeVisible()
  await expect(page.getByRole('link', { name: '进入 MinerU 解析' })).toBeVisible()
  await expect(page.getByRole('link', { name: '进入审核页' })).toBeVisible()
})

test('mineru stage page exposes stage navigation and upload entry', async ({ page }) => {
  await page.goto('/import/mineru')
  await expect(page.getByRole('heading', { name: '导入中心' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'MinerU 解析' })).toBeVisible()
  await expect(page.getByRole('link', { name: '切题' })).toBeVisible()
  await expect(page.getByRole('link', { name: '分类' })).toBeVisible()
  await expect(page.getByRole('button', { name: '选择文件', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '选择文件夹' })).toBeVisible()
  await expect(page.getByText('上传后默认只执行 MinerU 解析，不会自动切题。')).toBeVisible()
})

test('mineru stage keeps the folder picker separate from the dropzone file input', async ({ page }) => {
  await page.goto('/import/mineru')
  await expect(page.getByRole('button', { name: '选择文件夹' })).toBeEnabled()
  await expect(page.getByTestId('folder-input')).toHaveAttribute('webkitdirectory')
  await expect(page.getByTestId('import-dropzone').locator('input[webkitdirectory]')).toHaveCount(0)
})
