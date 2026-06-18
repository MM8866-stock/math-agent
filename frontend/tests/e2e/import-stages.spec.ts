import { expect, test } from '@playwright/test'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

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

test('mineru stage folder button opens the native folder picker input', async ({ page }) => {
  await page.goto('/import/mineru')
  const chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '选择文件夹', exact: true }).click()
  const chooser = await chooserPromise
  expect(chooser.isMultiple()).toBe(true)
})

test('mineru stage clear button resets the pending upload picker', async ({ page }) => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'math-agent-import-'))
  const pdfBuffer = Buffer.from('%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n')
  const pdfPath = path.join(tempDir, 'clear-smoke.pdf')
  fs.writeFileSync(pdfPath, pdfBuffer)

  await page.goto('/import/mineru')
  let chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '选择文件', exact: true }).click()
  await (await chooserPromise).setFiles(pdfPath)
  await expect(page.getByText('待上传队列 1 个文件')).toBeVisible()

  await page.getByTestId('clear-pending-files').click()
  await expect(page.getByText('待上传队列 0 个文件')).toBeVisible()
  await expect(page.getByText('当前还没有待上传文件。')).toBeVisible()

  chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '选择文件', exact: true }).click()
  await (await chooserPromise).setFiles(pdfPath)
  await expect(page.getByText('待上传队列 1 个文件')).toBeVisible()
})
