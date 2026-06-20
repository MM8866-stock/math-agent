import { expect, test, type Page } from '@playwright/test'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

type WorkstationFile = {
  file_id: string
  batch_id: string
  batch_name: string
  filename: string
  total_pages: number | null
  parse_status: string
  draft_count: number
  latest_task: {
    task_id: string
    status: string
    current_step: string
    steps: Array<{ step: string; status: string; progress: number }>
    started_at: null
    finished_at: null
  }
  error?: { code?: string; message?: string } | null
}

function splitReadyFile(overrides: Partial<WorkstationFile> = {}): WorkstationFile {
  return {
    file_id: 'file-ready-split',
    batch_id: 'batch-1',
    batch_name: '昨天未完成批次',
    filename: 'split-ready.pdf',
    total_pages: 3,
    parse_status: 'uploaded',
    draft_count: 0,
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
    ...overrides,
  }
}

function mineruQueuedFile(overrides: Partial<WorkstationFile> = {}): WorkstationFile {
  return {
    file_id: 'file-needs-mineru',
    batch_id: 'batch-1',
    batch_name: '昨天未完成批次',
    filename: 'needs-mineru.pdf',
    total_pages: null,
    parse_status: 'uploaded',
    draft_count: 0,
    latest_task: {
      task_id: 'task-mineru-queued',
      status: 'queued',
      current_step: 'mineru',
      steps: [
        { step: 'mineru', status: 'queued', progress: 0 },
        { step: 'split', status: 'queued', progress: 0 },
        { step: 'classify', status: 'queued', progress: 0 },
      ],
      started_at: null,
      finished_at: null,
    },
    ...overrides,
  }
}

function classifyReadyFile(overrides: Partial<WorkstationFile> = {}): WorkstationFile {
  return {
    file_id: 'file-ready-classify',
    batch_id: 'batch-1',
    batch_name: '昨天未完成批次',
    filename: 'classify-ready.pdf',
    total_pages: 8,
    parse_status: 'uploaded',
    draft_count: 6,
    latest_task: {
      task_id: 'task-split-done',
      status: 'succeeded',
      current_step: 'split',
      steps: [
        { step: 'mineru', status: 'succeeded', progress: 1 },
        { step: 'split', status: 'succeeded', progress: 1 },
        { step: 'classify', status: 'queued', progress: 0 },
      ],
      started_at: null,
      finished_at: null,
    },
    ...overrides,
  }
}

function splitPausedFile(overrides: Partial<WorkstationFile> = {}): WorkstationFile {
  return splitReadyFile({
    file_id: 'file-paused-split',
    filename: 'split-paused.pdf',
    error: { code: 'PAUSED', message: '阶段已暂停，可稍后继续执行。' },
    latest_task: {
      task_id: 'task-paused-split',
      status: 'canceled',
      current_step: 'split',
      steps: [
        { step: 'mineru', status: 'succeeded', progress: 1 },
        { step: 'split', status: 'canceled', progress: 0.42 },
        { step: 'classify', status: 'queued', progress: 0 },
      ],
      started_at: null,
      finished_at: null,
    },
    ...overrides,
  })
}

function splitRunningFile(overrides: Partial<WorkstationFile> = {}): WorkstationFile {
  return splitReadyFile({
    file_id: 'file-running-split',
    filename: 'split-running.pdf',
    parse_status: 'splitting',
    latest_task: {
      task_id: 'task-running-split',
      status: 'running',
      current_step: 'split',
      steps: [
        { step: 'mineru', status: 'succeeded', progress: 1 },
        { step: 'split', status: 'running', progress: 0.42 },
        { step: 'classify', status: 'queued', progress: 0 },
      ],
      started_at: null,
      finished_at: null,
    },
    ...overrides,
  })
}

async function routeBatchWorkstation(
  page: Page,
  files: WorkstationFile[],
  batch = { batch_id: 'batch-1', name: '昨天未完成批次' },
) {
  await page.route(`**/api/v1/files/batches/${batch.batch_id}**`, async (route) => {
    await route.fulfill({
      json: {
        total: files.length,
        page: 1,
        page_size: 100,
        items: files.map((file) => ({
          ...file,
          file_type: 'pdf',
          subject: 'math',
          stage: 'high_school',
          grade: null,
          low_confidence_count: 0,
          quality_warnings: [],
          error: file.error ?? null,
          created_at: '2026-06-19T00:00:00Z',
          updated_at: '2026-06-19T00:00:00Z',
        })),
      },
    })
  })

  await page.route('**/api/v1/files/batches', async (route) => {
    await route.fulfill({
      json: [
        {
          batch_id: batch.batch_id,
          name: batch.name,
          description: null,
          total_count: files.length,
          uploaded_count: files.filter((file) => file.parse_status === 'uploaded').length,
          running_count: files.filter((file) => file.latest_task.status === 'running').length,
          failed_count: files.filter((file) => file.parse_status === 'failed').length,
          paused_count: files.filter((file) => file.error?.code === 'PAUSED').length,
          canceled_count: 0,
          review_pending_count: files.filter((file) => file.parse_status === 'review_pending').length,
          published_count: 0,
          archived_count: 0,
          created_at: '2026-06-19T00:00:00Z',
          updated_at: '2026-06-19T00:00:00Z',
        },
      ],
    })
  })
}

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

  await routeBatchWorkstation(page, [splitReadyFile()])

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

test('mineru upload assigns files to a new batch and keeps the batch selected', async ({ page }) => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'math-agent-import-batch-'))
  const pdfPath = path.join(tempDir, 'batch-upload.pdf')
  fs.writeFileSync(pdfPath, Buffer.from('%PDF-1.4\nbatch upload\n%%EOF\n'))
  let uploaded = false
  const uploadPayloads: string[] = []

  await page.route('**/api/v1/files/batches/upload-batch**', async (route) => {
    await route.fulfill({
      json: {
        total: uploaded ? 1 : 0,
        page: 1,
        page_size: 100,
        items: uploaded
          ? [
              {
                ...splitReadyFile({
                  file_id: 'uploaded-file',
                  batch_id: 'upload-batch',
                  batch_name: '批次上传测试',
                  filename: 'batch-upload.pdf',
                  total_pages: null,
                  latest_task: {
                    task_id: 'upload-task',
                    status: 'queued',
                    current_step: 'mineru',
                    steps: [
                      { step: 'mineru', status: 'queued', progress: 0 },
                      { step: 'split', status: 'queued', progress: 0 },
                      { step: 'classify', status: 'queued', progress: 0 },
                    ],
                    started_at: null,
                    finished_at: null,
                  },
                }),
                file_type: 'pdf',
                subject: 'math',
                stage: 'high_school',
                grade: null,
                low_confidence_count: 0,
                quality_warnings: [],
                error: null,
                created_at: '2026-06-20T00:00:00Z',
                updated_at: '2026-06-20T00:00:00Z',
              },
            ]
          : [],
      },
    })
  })

  await page.route('**/api/v1/files/batches', async (route) => {
    await route.fulfill({
      json: uploaded
        ? [
            {
              batch_id: 'upload-batch',
              name: '批次上传测试',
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
              created_at: '2026-06-20T00:00:00Z',
              updated_at: '2026-06-20T00:00:00Z',
            },
          ]
        : [],
    })
  })

  await page.route('**/api/v1/files?*', async (route) => {
    await route.fulfill({
      json: { total: 0, page: 1, page_size: 100, items: [] },
    })
  })

  await page.route('**/api/v1/files/upload', async (route) => {
    uploadPayloads.push(route.request().postData() || '')
    uploaded = true
    await route.fulfill({
      status: 202,
      json: {
        file_id: 'uploaded-file',
        task_id: 'upload-task',
        parse_status: 'uploaded',
        polling_url: '/api/v1/tasks/upload-task',
        batch_id: 'upload-batch',
        batch_name: '批次上传测试',
      },
    })
  })

  await page.goto('/import/mineru')
  await page.getByPlaceholder('新批次名称').fill('批次上传测试')
  await expect(page.getByPlaceholder('新批次名称')).toHaveValue('批次上传测试')

  const chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '选择文件', exact: true }).click()
  await (await chooserPromise).setFiles(pdfPath)
  await expect(page.getByText('待上传队列 1 个文件')).toBeVisible()

  await page.getByRole('button', { name: '上传待处理' }).click()

  await expect.poll(() => uploadPayloads.length).toBe(1)
  expect(uploadPayloads[0]).toContain('name="batch_name"')
  expect(uploadPayloads[0]).toContain('批次上传测试')
  await expect(page.getByLabel('导入批次')).toHaveValue('upload-batch')
  await expect(page.getByText('batch-upload.pdf')).toBeVisible()
  await expect(page.getByText('当前列表 1 个，已选 0 个')).toBeVisible()
})

test('stage pages render files only in the correct pipeline phase', async ({ page }) => {
  await routeBatchWorkstation(page, [
    mineruQueuedFile(),
    splitReadyFile(),
    classifyReadyFile(),
  ])

  await page.goto('/import/mineru')
  await expect(page.getByText('needs-mineru.pdf')).toBeVisible()
  await expect(page.getByText('split-ready.pdf')).toHaveCount(0)
  await expect(page.getByText('classify-ready.pdf')).toHaveCount(0)
  await expect(page.getByText('当前列表 1 个，已选 0 个')).toBeVisible()

  await page.goto('/import/split')
  await expect(page.getByText('split-ready.pdf')).toBeVisible()
  await expect(page.getByText('needs-mineru.pdf')).toHaveCount(0)
  await expect(page.getByText('classify-ready.pdf')).toHaveCount(0)
  await expect(page.getByText('3 题')).toHaveCount(0)

  await page.goto('/import/classify')
  await expect(page.getByText('classify-ready.pdf')).toBeVisible()
  await expect(page.getByText('needs-mineru.pdf')).toHaveCount(0)
  await expect(page.getByText('split-ready.pdf')).toHaveCount(0)
  await expect(page.getByText('6 题')).toBeVisible()
})

test('stage workstation restores running display after browser refresh', async ({ page }) => {
  await routeBatchWorkstation(page, [splitRunningFile()])

  await page.goto('/import/split')
  await expect(page.getByLabel('导入批次')).toHaveValue('batch-1')
  await expect(page.getByText('split-running.pdf')).toBeVisible()
  await expect(page.getByText('切题中')).toBeVisible()
  await expect(page.getByText('进行中 · 42%')).toBeVisible()
  await expect(page.getByRole('button', { name: '运行', exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: '暂停', exact: true })).toBeEnabled()

  await page.reload()
  await expect(page.getByLabel('导入批次')).toHaveValue('batch-1')
  await expect(page.getByText('split-running.pdf')).toBeVisible()
  await expect(page.getByText('进行中 · 42%')).toBeVisible()
  await expect(page.getByRole('button', { name: '运行', exact: true })).toBeDisabled()
})

test('stage workstation polls running progress without blocking the page', async ({ page }) => {
  const running = splitRunningFile()
  await routeBatchWorkstation(page, [running])

  await page.goto('/import/split')
  await expect(page.getByText('split-running.pdf')).toBeVisible()
  await expect(page.getByText('进行中 · 42%')).toBeVisible()

  running.latest_task.steps = [
    { step: 'mineru', status: 'succeeded', progress: 1 },
    { step: 'split', status: 'running', progress: 0.72 },
    { step: 'classify', status: 'queued', progress: 0 },
  ]

  await expect(page.getByText('进行中 · 72%')).toBeVisible({ timeout: 7000 })
  await expect(page.getByText('正在加载阶段文件...')).toHaveCount(0)
})

test('stage workstation does not continue a batch when nothing is paused', async ({ page }) => {
  const retryPayloads: unknown[] = []
  await routeBatchWorkstation(page, [splitReadyFile()])
  await page.route('**/api/v1/files/bulk/retry', async (route) => {
    retryPayloads.push(route.request().postDataJSON())
    await route.fulfill({ status: 202, json: { total: 0, success_count: 0, failed_count: 0, items: [] } })
  })

  await page.goto('/import/split')
  await expect(page.getByText('split-ready.pdf')).toBeVisible()
  await expect(page.getByRole('button', { name: '继续当前批次' })).toBeDisabled()
  expect(retryPayloads).toHaveLength(0)
})

test('stage workstation sends correct payloads for paused continue, pause, and cancel', async ({ page }) => {
  const retryPayloads: unknown[] = []
  const pausePayloads: unknown[] = []
  const cancelPayloads: unknown[] = []

  await routeBatchWorkstation(page, [splitPausedFile(), splitRunningFile()])

  await page.route('**/api/v1/files/bulk/retry', async (route) => {
    retryPayloads.push(route.request().postDataJSON())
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
  await page.route('**/api/v1/files/bulk/pause', async (route) => {
    pausePayloads.push(route.request().postDataJSON())
    await route.fulfill({
      json: {
        total: 1,
        success_count: 1,
        failed_count: 0,
        items: [{ file_id: 'file-ready-split', ok: true }],
      },
    })
  })
  await page.route('**/api/v1/files/bulk/cancel', async (route) => {
    cancelPayloads.push(route.request().postDataJSON())
    await route.fulfill({
      json: {
        total: 1,
        success_count: 1,
        failed_count: 0,
        items: [{ file_id: 'file-ready-split', ok: true }],
      },
    })
  })

  page.on('dialog', (dialog) => dialog.accept())
  await page.goto('/import/split')

  await page.getByRole('button', { name: '继续当前批次' }).click()
  await expect.poll(() => retryPayloads.length).toBe(1)
  expect(retryPayloads[0]).toEqual({
    file_ids: ['file-paused-split'],
    retry_from: 'split',
    target_step: 'split',
  })

  await page.getByLabel('选择 split-running.pdf').check()
  await page.getByRole('button', { name: '暂停选中' }).click()
  await expect.poll(() => pausePayloads.length).toBe(1)
  expect(pausePayloads[0]).toEqual({ file_ids: ['file-running-split'] })

  await page.getByLabel('选择 split-running.pdf').uncheck()
  await page.getByLabel('选择 split-paused.pdf').check()
  await page.getByRole('button', { name: '取消选中' }).click()
  await expect.poll(() => cancelPayloads.length).toBe(1)
  expect(cancelPayloads[0]).toEqual({ file_ids: ['file-paused-split'] })
})
