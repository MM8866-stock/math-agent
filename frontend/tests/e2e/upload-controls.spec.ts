import { expect, test } from '@playwright/test'
import fs from 'fs/promises'
import os from 'os'
import path from 'path'

const HOME_URL = 'http://127.0.0.1:3000/'
const PDF_BYTES = Buffer.from('%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n')

test.describe('upload controls', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      window.localStorage.clear()
    })
  })

  test('file button opens chooser, accepts a file, and does not emit HMR websocket errors', async ({
    page,
  }) => {
    const consoleErrors: string[] = []
    page.on('console', (message) => {
      if (message.type() !== 'error') return
      const text = message.text()
      if (text.includes('webpack-hmr') || text.includes('WebSocket connection')) {
        consoleErrors.push(text)
      }
    })

    await page.goto(HOME_URL)
    await expect(page.getByRole('heading', { name: '题库 MVP' })).toBeVisible()

    const fileButton = page.getByRole('button', { name: '选择文件', exact: true })
    await expect(fileButton).toBeVisible()

    const chooserPromise = page.waitForEvent('filechooser')
    await fileButton.click()
    const chooser = await chooserPromise

    await chooser.setFiles({
      name: '测试讲义.pdf',
      mimeType: 'application/pdf',
      buffer: PDF_BYTES,
    })

    await expect(page.getByText('测试讲义.pdf', { exact: true })).toBeVisible()
    await page.waitForTimeout(1500)
    expect(consoleErrors).toEqual([])
  })

  test('folder button opens chooser and accepts multiple files', async ({ page }) => {
    await page.goto(HOME_URL)

    const folderInput = page.locator('input[webkitdirectory]')
    await expect(folderInput).toHaveCount(1)

    const folderButton = page.getByRole('button', {
      name: '选择文件夹',
      exact: true,
    })
    await expect(folderButton).toBeVisible()

    const chooserPromise = page.waitForEvent('filechooser')
    await folderButton.click()
    const chooser = await chooserPromise

    const tempDir = await fs.mkdtemp(path.join(os.tmpdir(), 'math-agent-upload-'))
    await fs.writeFile(path.join(tempDir, '讲义-01.pdf'), PDF_BYTES)
    await fs.writeFile(path.join(tempDir, '讲义-02.pdf'), PDF_BYTES)
    await chooser.setFiles(tempDir)

    await expect(page.getByText('讲义-01.pdf', { exact: true })).toBeVisible()
    await expect(page.getByText('讲义-02.pdf', { exact: true })).toBeVisible()
  })
})
