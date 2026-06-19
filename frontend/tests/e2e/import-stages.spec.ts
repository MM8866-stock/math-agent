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

test('stage workstation supports batch selection and bulk run payload', async ({ page }) => {
  const bulkRequests: unknown[] = []

  await page.route('**/api/v1/files/batches/batch-1**', async (route) => {
    await route.fulfill({
      json: {
        total: 1,
        page: 1,
        page_size: 100,
        items: [
          {
            file_id: 'file-ready-split',
            batch_id: 'batch-1',
            batch_name: '昨天未完成批次',
            filename: 'split-ready.pdf',
            file_type: 'pdf',
            subject: 'math',
            stage: 'high_school',
            grade: null,
            total_pages: 3,
            parse_status: 'uploaded',
            draft_count: 0,
            low_confidence_count: 0,
            quality_warnings: [],
            error: null,
            latest_task: {
              task_id: 'task-mineru',
              status: 'succeeded',
              current_step: 'mineru',
              steps: [
                { step: 'mineru', status: 'succeeded', progress: 1 },
                { step: 'split', status: 'queued', progress: 0 },
                { step: 'classify', status: 'queued', progress: 0 },
              ],
              started_at: null,
              finished_at: null,
            },
            created_at: '2026-06-19T00:00:00Z',
            updated_at: '2026-06-19T00:00:00Z',
          },
        ],
      },
    })
  })

  await page.route('**/api/v1/files/batches', async (route) => {
    await route.fulfill({
      json: [
        {
          batch_id: 'batch-1',
          name: '昨天未完成批次',
          description: null,
          total_count: 1,
          uploaded_count: 1,
          running_count: 0,
          failed_count: 0,
          paused_count: 0,
          canceled_count: 0,
          review_pending_count: 0,
          published_count: 0,
          archived_count: 0,
          created_at: '2026-06-19T00:00:00Z',
          updated_at: '2026-06-19T00:00:00Z',
        },
      ],
    })
  })

  await page.route('**/api/v1/files/bulk/retry', async (route) => {
    bulkRequests.push(route.request().postDataJSON())
    await route.fulfill({
      status: 202,
      json: {
        total: 1,
        success_count: 1,
        failed_count: 0,
        items: [{ file_id: 'file-ready-split', ok: true, task_id: 'task-split' }],
      },
    })
  })

  await page.goto('/import/split')
  await expect(page.getByLabel('导入批次')).toHaveValue('batch-1')
  await expect(page.getByText('split-ready.pdf')).toBeVisible()

  await page.getByLabel('选择 split-ready.pdf').check()
  await page.getByRole('button', { name: '运行选中' }).click()

  await expect.poll(() => bulkRequests.length).toBe(1)
  expect(bulkRequests[0]).toEqual({
    file_ids: ['file-ready-split'],
    retry_from: 'split',
    target_step: 'split',
  })
})
