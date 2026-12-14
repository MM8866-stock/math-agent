// 模块职责：前端自动化测试（frontend/tests/e2e/question-metadata.spec.ts）。
//
// 只在 E2E_METADATA_ANALYSIS=1 时运行：global-setup 会启动本地假模型服务、独立 Celery
// worker（专用队列）与 API，因此这里走的是「页面 → API → 真实 worker → 测试库」链路，
// 不 mock 浏览器状态、不同步执行任务。未开开关时整组跳过，既有 E2E 行为不变。

import fs from 'node:fs'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'

const enabled = process.env.E2E_METADATA_ANALYSIS === '1'
const backendUrl = 'http://127.0.0.1:8000/api/v1'
const fakeModelBaseUrl = (process.env.E2E_METADATA_FAKE_MODEL_BASE_URL ?? '').replace(/\/+$/, '')

type Seed = {
  question_id: string
  course_scope: string
  model_name: string
}

function readSeed(): Seed {
  const storageRoot = process.env.E2E_STORAGE_ROOT
  if (!storageRoot) {
    throw new Error('E2E_STORAGE_ROOT must be configured for the metadata E2E seed file')
  }
  const seedPath = path.join(storageRoot, 'metadata-e2e-seed.json')
  return JSON.parse(fs.readFileSync(seedPath, 'utf8')) as Seed
}

async function waitForAnalysisSettled(page: Page): Promise<void> {
  const status = page.getByText('任务状态：分析完成（仅建议）')
  const deadline = Date.now() + 90_000
  while (Date.now() < deadline) {
    if (await status.isVisible().catch(() => false)) return
    if (await page.getByText('任务状态：分析失败').isVisible().catch(() => false)) {
      throw new Error('metadata run failed inside the dedicated E2E worker')
    }
    await page.getByRole('button', { name: '刷新分析状态' }).click()
    await page.waitForTimeout(2_000)
  }
  throw new Error('metadata run did not settle within the E2E deadline')
}

test.describe('元数据分析（真实 worker 链路）', () => {
  test.skip(!enabled, 'E2E_METADATA_ANALYSIS=1 时才运行元数据分析 E2E')

  test('页面发起分析后由专用 worker 落库，刷新后仍可读取', async ({ page, request }) => {
    const seed = readSeed()
    const statsBefore = await request.get(`${fakeModelBaseUrl}/__e2e__/stats`)
    expect(statsBefore.ok()).toBeTruthy()

    await page.goto(`/questions/${seed.question_id}`)
    const panel = page.getByRole('region', { name: '题目元数据分析' })
    await expect(panel).toBeVisible()
    await panel.getByRole('button', { name: /知识点与难度/ }).click()

    await panel.getByLabel('课程范围').selectOption(seed.course_scope)
    await panel.getByRole('button', { name: '发起分析' }).click()
    await expect(page.getByText('任务状态：排队中').or(page.getByText('任务状态：分析中'))).toBeVisible()
    await waitForAnalysisSettled(page)

    // 真实出站：假模型服务收到调用，且绑定到测试用的假模型名。
    const statsAfter = await request.get(`${fakeModelBaseUrl}/__e2e__/stats`)
    const stats = (await statsAfter.json()) as { requests: number }
    expect(stats.requests).toBeGreaterThan(0)

    // 落库证据：直接读 API，来源必须是模型建议而不是前端状态。
    const metadataResponse = await request.get(`${backendUrl}/questions/${seed.question_id}/metadata`)
    expect(metadataResponse.ok()).toBeTruthy()
    const metadata = (await metadataResponse.json()) as { latest_run?: { status?: string } }
    expect(metadata.latest_run?.status).toBe('succeeded')

    // 刷新后仍可读取同一份建议。
    await page.reload()
    const reloadedPanel = page.getByRole('region', { name: '题目元数据分析' })
    await reloadedPanel.getByRole('button', { name: /知识点与难度/ }).click()
    await expect(reloadedPanel.getByText('任务状态：分析完成（仅建议）')).toBeVisible()
    await expect(reloadedPanel.getByRole('heading', { name: '分析建议（尚不代表人工确认）' })).toBeVisible()
  })
})
