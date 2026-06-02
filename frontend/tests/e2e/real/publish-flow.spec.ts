import { expect, test } from '@playwright/test'
import path from 'path'

// Use longer timeout for real E2E
test.setTimeout(60000)

test.describe('Real E2E Publish Flow', () => {
  test('upload, review, and publish a file', async ({ page }) => {
    // 1. Upload File
    await page.goto('/')
    await expect(page.getByRole('heading', { name: '题库 MVP' })).toBeVisible()
    
    // Find the file input and set a real file
    const filePath = path.resolve(__dirname, '../../../../空间向量运算(学生版).pdf')
    await page.locator('input[type="file"]').setInputFiles(filePath)
    
    // Start upload
    await page.getByRole('button', { name: '上传' }).click()
    
    // Wait for upload success and navigate to review page (click 进入审核 →)
    await page.getByRole('link', { name: '进入审核 →' }).click({ timeout: 15000 })
    
    await expect(page.getByText('草稿审核')).toBeVisible()

    // Since our backend intercepts and mocks MinerU processing with a fake 1s delay
    // and celery eagerly processes it, the drafts should appear almost immediately.
    // The E2E mock has 2 drafts (question 1 and 2)
    
    // Wait for drafts to load by checking the list item
    await expect(page.getByText('#1').first()).toBeVisible({ timeout: 10000 })
    
    // 2. Review and Edit
    // Click edit on the first draft in the list
    await page.getByText('#1').first().click()
    
    // Now wait for the detail view to show "题目 #1"
    await expect(page.getByText('题目 #1')).toBeVisible()
    await page.getByRole('button', { name: '编辑' }).first().click()
    
    // Fill stem
    const stemInput = page.locator('textarea').first()
    await stemInput.fill('已知集合 $A=\\{1,2,3,4\\}$，求 $A \\cap B$。修改版')
    
    // Save
    await page.getByRole('button', { name: '保存' }).click()
    
    // Publish
    const dialogPromise = page.waitForEvent('dialog')
    await page.getByRole('button', { name: '确认入库' }).first().click()
    const dialog = await dialogPromise
    await dialog.accept()
    
    // After publishing, the draft might disappear or stay with published status
    // 3. Search in Questions Bank
    await page.goto('/questions')
    await page.getByPlaceholder('搜索').fill('已知集合')
    await page.getByRole('button', { name: '搜索' }).click()
    
    // Expect to see the modified stem (check plain text only since KaTeX breaks innerText)
    await expect(page.locator('body')).toContainText('修改版')
  })
})
