import { createHmac } from 'node:crypto'

import { expect, test } from '@playwright/test'

import { E2E_JWT_SECRET } from './runtime'


const backendE2EEnabled = process.env.E2E_START_BACKEND === '1'
const fakeProviderEnabled = process.env.E2E_START_FAKE_PROVIDER === '1'

interface ReviewPolicyResponse {
  version: number
  auto_approve_enabled: boolean
  auto_approve_min_confidence: number
  provisional_min_confidence: number
  random_sample_rate: number
  similar_candidate_threshold: number
  auto_duplicate_threshold: number
}


function createRegularUserToken() {
  const encodedHeader = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url')
  const encodedPayload = Buffer.from(JSON.stringify({
    user_id: '00000000-0000-0000-0000-000000000002',
    role: 'user',
    exp: Math.floor(Date.now() / 1000) + 300,
  })).toString('base64url')
  const signed = `${encodedHeader}.${encodedPayload}`
  const signature = createHmac('sha256', E2E_JWT_SECRET).update(signed).digest('base64url')
  return `${signed}.${signature}`
}


test.describe('模型服务中心隔离端到端链路', () => {
  test.skip(
    !backendE2EEnabled || !fakeProviderEnabled,
    '需要显式启动隔离后端和 loopback fake provider',
  )

  test('管理员完成模板、发现、草稿和试算；普通用户被真实接口拒绝', async ({ page, request }) => {
    const forbidden = await request.get(
      'http://127.0.0.1:8000/api/v1/settings/model-providers',
      { headers: { Authorization: `Bearer ${createRegularUserToken()}` } },
    )
    expect(forbidden.status()).toBe(403)
    await expect(forbidden.json()).resolves.toMatchObject({
      error: { code: 'PERMISSION_DENIED' },
    })

    const currentPolicyResponse = await request.get('/api/v1/settings/review-policy')
    expect(currentPolicyResponse.status()).toBe(200)
    const currentPolicy = await currentPolicyResponse.json() as ReviewPolicyResponse
    const updatedPolicyResponse = await request.put('/api/v1/settings/review-policy', {
      data: {
        ...currentPolicy,
        version: currentPolicy.version,
        similar_candidate_threshold: 0.6,
        auto_duplicate_threshold: 0.7,
      },
    })
    expect(updatedPolicyResponse.status()).toBe(200)
    await expect(updatedPolicyResponse.json()).resolves.toMatchObject({
      version: currentPolicy.version + 1,
      similar_candidate_threshold: 0.6,
      auto_duplicate_threshold: 0.7,
    })

    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto('/settings/models')
    await expect(page.getByRole('heading', { name: '模型服务' })).toBeVisible()

    await page.getByRole('tab', { name: '服务商连接' }).click()
    await page.getByRole('button', { name: '添加服务商' }).click()
    await page.getByLabel('服务商模板').selectOption('target:e2e-fake-provider')
    await expect(page.getByText('已选择部署目标：e2e-fake-provider。浏览器不会提交地址、端口或 IP。')).toBeVisible()
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await expect(page.getByText('服务商已添加。请执行连接测试确认可用性。')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'E2E Fake Provider' })).toBeVisible()

    const connectionTestResponse = page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && /\/api\/v1\/settings\/model-providers\/[^/]+\/test$/.test(response.url())
    ))
    await page.getByRole('button', { name: '测试连接' }).click()
    await expect((await connectionTestResponse).json()).resolves.toMatchObject({ status: 'success' })
    await expect(page.getByText('连接测试成功。')).toBeVisible()
    await page.getByRole('button', { name: '发现模型' }).click()
    const discovery = page.getByRole('dialog', { name: '可用模型 · E2E Fake Provider' })
    await expect(discovery.getByText('e2e-embedding-1024')).toBeVisible()
    await discovery.getByRole('button', { name: '关闭' }).click()

    await page.getByRole('tab', { name: '模型用途' }).click()
    await page.getByRole('button', { name: '编辑配置' }).click()
    await page.getByRole('button', { name: '保存草稿' }).click()
    await expect(page.getByText('待启用配置')).toBeVisible()
    await expect(page.getByText('配置草稿')).toBeVisible()
    await page.getByRole('button', { name: '测试当前草稿' }).click()
    await expect(page.getByText('可启用', { exact: true })).toBeVisible()

    await page.getByRole('tab', { name: '在线调试' }).click()
    await page.getByLabel('样本 A').fill('求解方程 2x + 3 = 7')
    await page.getByLabel('样本 B').fill('解方程 2x + 3 等于 7')
    await page.getByRole('button', { name: '计算相似度' }).click()
    const result = page.getByRole('region', { name: '试算结果' })
    await expect(result).toBeVisible()
    await expect(result).toContainText('阈值：建议复核 0.6000 · 自动重复 0.7000')
    await expect(page.getByText('仅试算，未修改题库。')).toBeVisible()

    // The fake provider is configured to fail after the first four accepted
    // upstream operations. The UI must surface that distinct failure safely.
    await page.getByRole('button', { name: '计算相似度' }).click()
    await expect(page.getByText('模型服务暂时不可用，请稍后重试。', { exact: true })).toBeVisible()

    // This sixth diagnostic request is stopped by the isolated Redis limiter
    // before any further fake-provider request can be sent.
    await page.getByRole('button', { name: '计算相似度' }).click()
    await expect(page.getByText('请求过于频繁，请稍后重试。', { exact: true })).toBeVisible()

    await page.setViewportSize({ width: 375, height: 844 })
    await page.getByRole('tab', { name: '服务商连接' }).click()
    await expect(page.getByRole('heading', { name: '服务商连接' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'E2E Fake Provider' })).toBeVisible()
  })
})
