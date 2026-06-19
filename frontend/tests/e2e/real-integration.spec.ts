import { expect, test } from '@playwright/test'
import path from 'node:path'

test('full import workflow', async ({ page }) => {
  // 增加超时，因为外部 API 和大模型任务运行较慢。我们将超时设置为 10 分钟
  test.setTimeout(600_000)

  // 1. 打开 MinerU 页面
  await page.goto('/import/mineru')
  await expect(page.getByRole('heading', { name: '导入中心' })).toBeVisible()

  // 2. 准备上传测试 PDF
  const testPdfPath = path.resolve(__dirname, '../fixtures/test.pdf')
  
  // 3. 准备拦截上传请求
  const uploadResponsePromise = page.waitForResponse(response => 
    response.url().includes('/files/upload') && 
    response.request().method() === 'POST'
  )

  // 4. 点击“选择文件”按钮并上传
  const chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '选择文件', exact: true }).click()
  const chooser = await chooserPromise
  await chooser.setFiles(testPdfPath)

  // 5. 等待待上传队列更新
  await expect(page.getByText('待上传队列 1 个文件')).toBeVisible()

  // 6. 点击“上传待处理”
  await page.getByRole('button', { name: '上传待处理' }).click()

  // 7. 等待上传接口响应，解析获取唯一的 file_id
  const uploadResponse = await uploadResponsePromise
  const responseData = await uploadResponse.json()
  const fileId = responseData.file_id || responseData.id
  console.log(`Uploaded test file. ID: ${fileId}`)

  // 8. 唯一定位该文件卡片
  const cardLocator = page.locator('article', { hasText: fileId })
  await expect(cardLocator).toBeVisible({ timeout: 25_000 })

  // 9. 等待 MinerU 阶段完成（卡片从 MinerU 页消失）
  console.log('Waiting for MinerU stage to finish...')
  const mineruStart = Date.now()
  while (Date.now() - mineruStart < 180_000) {
    await page.waitForTimeout(5000)
    await page.reload()
    await page.waitForTimeout(3000)
    const isHidden = await cardLocator.isHidden()
    if (isHidden) break
  }
  await expect(cardLocator).toBeHidden()
  console.log('MinerU parsing finished, card is no longer on MinerU page')

  // 10. 跳转到切题页面 `/import/split`
  await page.goto('/import/split')
  const splitCardLocator = page.locator('article', { hasText: fileId })
  await expect(splitCardLocator).toBeVisible({ timeout: 15_000 })

  // 11. 点击“运行本阶段”
  console.log('Running Split stage...')
  await splitCardLocator.getByRole('button', { name: '运行本阶段' }).click()

  // 12. 等待它从切题页消失（进入分类页）
  const splitStart = Date.now()
  while (Date.now() - splitStart < 300_000) { // 拉长切题阶段等待到 5 分钟
    await page.waitForTimeout(5000)
    await page.reload()
    await page.waitForTimeout(3000)
    const isHidden = await splitCardLocator.isHidden()
    if (isHidden) break
  }
  await expect(splitCardLocator).toBeHidden()
  console.log('Split stage finished, card is no longer on Split page')

  // 13. 跳转到分类页面 `/import/classify`
  await page.goto('/import/classify')
  const classifyCardLocator = page.locator('article', { hasText: fileId })
  await expect(classifyCardLocator).toBeVisible({ timeout: 15_000 })

  // 14. 点击“运行本阶段”
  console.log('Running Classify stage...')
  await classifyCardLocator.getByRole('button', { name: '运行本阶段' }).click()

  // 15. 等待它从分类页消失（进入审核区）
  const classifyStart = Date.now()
  while (Date.now() - classifyStart < 180_000) { // 拉长分类阶段等待到 3 分钟
    await page.waitForTimeout(5000)
    await page.reload()
    await page.waitForTimeout(3000)
    const isHidden = await classifyCardLocator.isHidden()
    if (isHidden) break
  }
  await expect(classifyCardLocator).toBeHidden()
  console.log('Classify stage finished, card is no longer on Classify page')

  // 16. 跳转到审核页面 `/review?file_id=<fileId>`
  await page.goto(`/review?file_id=${fileId}`)
  await expect(page.getByText('草稿审核')).toBeVisible({ timeout: 15_000 })

  // 17. 应该能看到至少一个草稿题目卡片，并加载其内容
  const draftCard = page.locator('[data-testid^="draft-card-"]').first()
  await expect(draftCard).toBeVisible({ timeout: 15_000 })
  await draftCard.click()
  await expect(page.locator('h3', { hasText: '题目 #' })).toBeVisible({ timeout: 5_000 })
  console.log('Successfully navigated to review page and verified draft loading')
})

test('bulk clear import tasks', async ({ page }) => {
  // 1. 打开 MinerU 页面
  await page.goto('/import/mineru')
  await expect(page.getByRole('heading', { name: '导入中心' })).toBeVisible()

  // 2. 上传一个 PDF 文件制造任务卡片
  const testPdfPath = path.resolve(__dirname, '../fixtures/test.pdf')
  
  const chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '选择文件', exact: true }).click()
  const chooser = await chooserPromise
  await chooser.setFiles(testPdfPath)
  await expect(page.getByText('待上传队列 1 个文件')).toBeVisible()
  await page.getByRole('button', { name: '上传待处理' }).click()
  
  // 等待卡片出现
  const cardLocator = page.locator('article', { hasText: 'test.pdf' }).first()
  await expect(cardLocator).toBeVisible({ timeout: 25_000 })

  // 3. 检查“清空所有任务”按钮是否可见并点击
  const clearAllButton = page.getByRole('button', { name: '清空所有任务' })
  await expect(clearAllButton).toBeVisible()

  // 4. 确认弹窗
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('确定要取消当前所有正在导入的任务')
    await dialog.accept()
  })
  
  await clearAllButton.click()

  // 5. 验证卡片隐藏，按钮也隐藏
  await expect(cardLocator).toBeHidden({ timeout: 15_000 })
  await expect(clearAllButton).toBeHidden({ timeout: 15_000 })
  console.log('Successfully verified bulk clear functionality in E2E')
})
