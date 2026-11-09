// 模块职责：真实条件式智能组卷的浏览器端到端验收（真实 API、真实隔离库 questionbank_e2e，不用 mock）。
//
// 运行前提（由 frontend/tests/e2e/runtime.ts 与 global-setup.ts 强制）：
// - E2E_START_BACKEND=1：Playwright 启动隔离后端并重建 questionbank_e2e。
// - E2E_PAPER_COMPOSER=1：e2e_setup.py 写入本 spec 依赖的固定组卷种子。
// - 数据库只允许本机 questionbank_e2e，Redis 只允许本机 15 号库，storage 只允许 /tmp 下 math-agent-e2e-*。
// 本文件不替换任何组卷响应，所有断言都来自真实后端与真实快照字节。
import { createHmac } from 'node:crypto'

import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

import type { GenerationResult, PaperView } from '../../src/features/paper-composer/types'

/** 与 backend/tests/paper_composer_e2e_seed.py 保持一致的固定种子 ID。 */
const SEED_TAXONOMY_VERSION_ID = 'e2e00000-0000-4000-8000-000000000010'
const SEED_CHOICE_FIGURE_ID = 'e2e00000-0000-4000-8000-000000000001'
const SEED_CHOICE_DUPLICATE_ID = 'e2e00000-0000-4000-8000-000000000002'
const SEED_CHOICE_SECOND_ID = 'e2e00000-0000-4000-8000-000000000003'

const SEED_QUADRATIC_NAME = '一元二次方程'
const SEED_EMPTY_NAME = '空知识点（E2E 无题）'

const CHOICE_FIGURE_STEM = '二次函数 y=x²−4x+3 的图象的对称轴是'
const CHOICE_SECOND_STEM = '设集合 A={1,2,3}，B={2,3,4}，则 A∩B='
const SUBJECTIVE_STEM = '某小组 5 名同学的身高'
const PROOF_STEM = '已知 a>0，b>0，且 a+b=1'

/** 与 runtime.ts 的 isolatedEnvironmentOverrides.JWT_SECRET 一致；只用于隔离 E2E 的另一身份。 */
const E2E_JWT_SECRET = process.env.JWT_SECRET ?? 'dev-secret-change-in-production'
const OTHER_USER_ID = '00000000-0000-4000-8000-00000000beef'

const PREVIEWS = '/api/v1/paper-composer/previews'
const PAPERS = '/api/v1/composed-papers'
const IDENTITY = '/api/v1/paper-composer/identity'

test.describe.configure({ mode: 'serial' })

const E2E_SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR

/** 仅在显式提供目录时抓取真实页面截图，供人工视觉核对；不影响任何验收断言。 */
async function captureScreenshot(page: Page, name: string): Promise<void> {
  if (!E2E_SCREENSHOT_DIR) return
  await page.screenshot({ path: `${E2E_SCREENSHOT_DIR}/${name}.png`, fullPage: true })
}

async function setCounts(
  page: Page,
  counts: Partial<Record<'choice' | 'fill_blank' | 'subjective' | 'proof', number>>,
) {
  const labels = {
    choice: '选择题题量',
    fill_blank: '填空题题量',
    subjective: '解答题题量',
    proof: '证明题题量',
  } as const
  for (const kind of ['choice', 'fill_blank', 'subjective', 'proof'] as const) {
    await page.getByRole('spinbutton', { name: labels[kind] }).fill(String(counts[kind] ?? 0))
  }
}

/** 只读当前身份，供恢复记录的 sessionStorage 键与跨 owner 断言使用。 */
async function readIdentity(request: APIRequestContext): Promise<{ user_id: string, role: string }> {
  const response = await request.get(IDENTITY)
  expect(response.status(), 'identity 端点必须可用').toBe(200)
  return response.json()
}

/** 生成一次预览并返回真实响应体；断言确实是 POST /previews。 */
async function generatePreview(page: Page): Promise<GenerationResult> {
  const responsePromise = page.waitForResponse((response) => (
    response.url().endsWith(PREVIEWS) && response.request().method() === 'POST'
  ))
  await page.getByRole('button', { name: '自动生成' }).click()
  const response = await responsePromise
  expect(response.status(), '生成请求必须成功').toBe(200)
  return response.json()
}

/** 保存当前预览，返回真实 saved 快照。 */
async function savePreview(page: Page, title: string): Promise<PaperView> {
  await page.getByRole('textbox', { name: '试卷标题' }).fill(title)
  const responsePromise = page.waitForResponse((response) => (
    response.url().includes(`${PREVIEWS}/`) && response.url().endsWith('/save')
    && response.request().method() === 'POST'
  ))
  await page.getByRole('button', { name: '保存试卷' }).click()
  const response = await responsePromise
  expect(response.status(), '保存请求必须成功').toBe(200)
  return response.json()
}

/** 断言每个 img 都真正解码成功，而不是只数元素。 */
async function expectImagesDecoded(page: Page) {
  // 只统计真实的 <img>：带 role=img 的非图片节点没有 naturalWidth，不能当题图。
  const images = page.locator('img[src]')
  const count = await images.count()
  expect(count, '页面必须至少渲染一张真实题图').toBeGreaterThan(0)
  for (let index = 0; index < count; index += 1) {
    const image = images.nth(index)
    await expect(image).toBeVisible()
    await expect.poll(async () => image.evaluate((node) => (node as HTMLImageElement).naturalWidth))
      .toBeGreaterThan(0)
  }
}

/** 读取图片响应字节，确认服务端返回真实位图、私有缓存头与 nosniff。 */
async function imageBytes(request: APIRequestContext, url: string): Promise<Buffer> {
  const response = await request.get(url)
  expect(response.status(), `图片必须可读：${url}`).toBe(200)
  expect(response.headers()['content-type']).toContain('image/png')
  expect(response.headers()['cache-control']).toContain('no-store')
  expect(response.headers()['x-content-type-options']).toBe('nosniff')
  const body = await response.body()
  expect(body.subarray(0, 8)).toEqual(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))
  return body
}

/** 找到表格的横向滚动容器；窄屏必须局部滚动而不是让整页横向溢出。 */
async function expectTableScrollsLocally(
  page: Page,
  table = page.getByRole('region', { name: '题目数据表格' }).getByRole('table'),
) {
  const scroller = await table.evaluate((table) => {
    let node: HTMLElement | null = table.parentElement
    while (node) {
      if (node.scrollWidth > node.clientWidth) {
        return { scrollWidth: node.scrollWidth, clientWidth: node.clientWidth }
      }
      node = node.parentElement
    }
    return null
  })
  expect(scroller, '窄屏下表格必须有局部横向滚动容器').not.toBeNull()
  expect(scroller!.scrollWidth).toBeGreaterThan(scroller!.clientWidth)
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow, '整页不得横向溢出').toBeLessThanOrEqual(0)
}

/** 与后端 create_jwt_token 相同载荷（user_id/role/exp），只用于隔离 E2E 的另一身份。 */
function signE2EToken(userId: string, role: 'user' | 'admin'): string {
  const encode = (value: object) => Buffer.from(JSON.stringify(value)).toString('base64url')
  const header = encode({ alg: 'HS256', typ: 'JWT' })
  const payload = encode({ user_id: userId, role, exp: Math.floor(Date.now() / 1000) + 600 })
  const signature = createHmac('sha256', E2E_JWT_SECRET)
    .update(`${header}.${payload}`)
    .digest('base64url')
  return `${header}.${payload}.${signature}`
}

test.describe('真实组卷闭环', () => {
  test.skip(process.env.E2E_START_BACKEND !== '1' || process.env.E2E_PAPER_COMPOSER !== '1',
    '需要显式受控真实后端（E2E_START_BACKEND=1）与组卷种子（E2E_PAPER_COMPOSER=1）')

  test('按知识点严格选题：四型各 1 题、逐型缺口可保存、空知识点返回空卷', async ({ page, request }, testInfo) => {
    test.skip(testInfo.project.name !== 'chromium', '真实库写入只在 chromium 串行执行一次')
    await page.goto('/paper-composer')

    // 指定知识点：目录与知识点都来自种子。
    await page.getByRole('radio', { name: '指定知识点' }).check()
    await page.getByRole('combobox', { name: '知识目录' }).selectOption(SEED_TAXONOMY_VERSION_ID)
    await page.getByRole('checkbox', { name: SEED_QUADRATIC_NAME }).check()
    // 目录里只有知识节点可见，方法与易错点不得进入选项。
    await expect(page.getByRole('checkbox', { name: '配方法' })).toHaveCount(0)
    await expect(page.getByRole('checkbox', { name: '符号易错' })).toHaveCount(0)

    await setCounts(page, { choice: 1, fill_blank: 1, subjective: 1, proof: 1 })
    const generated = await generatePreview(page)
    expect(generated.result_status).toBe('complete')
    expect(generated.preview).not.toBeNull()
    const preview = generated.preview!

    // 四型各 1 题；选择题 3 道里两道指纹相同 → 去重后可用 2、实际 1。
    expect(preview.items).toHaveLength(4)
    expect(preview.items.map((item) => item.position)).toEqual([1, 2, 3, 4])
    expect(new Set(preview.items.map((item) => item.source_question_id)).size).toBe(4)
    expect(preview.counts.choice).toMatchObject({ requested: 1, available: 2, actual: 1, shortfall: 0 })

    const stems = preview.items.map((item) => String(item.snapshot.stem_text))
    expect(stems.some((stem) => stem.includes(CHOICE_FIGURE_STEM) || stem.includes(CHOICE_SECOND_STEM))).toBe(true)
    expect(stems.some((stem) => stem.includes(SUBJECTIVE_STEM))).toBe(true)
    expect(stems.some((stem) => stem.includes(PROOF_STEM))).toBe(true)
    await expect(page.getByRole('table', { name: '本次组卷的需求、可用、实际题量与缺口' })).toContainText('选择题')
    await expect(page.getByRole('button', { name: '保存试卷' })).toBeEnabled()

    // 1440：控件与真实题图在宽屏可用；390：整页不溢出、表格局部横滚。
    await page.setViewportSize({ width: 1440, height: 900 })
    await expect(page.getByRole('spinbutton', { name: '选择题题量' })).toHaveValue('1')
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByRole('spinbutton', { name: '选择题题量' })).toBeVisible()
    await expectTableScrollsLocally(page)
    await captureScreenshot(page, 'composer-390')

    // 逐型缺口：choice 需求 5 > 可用 2 → partial，实际 2 题仍可保存。
    await setCounts(page, { choice: 5, fill_blank: 0, subjective: 0, proof: 0 })
    const partial = await generatePreview(page)
    expect(partial.result_status).toBe('partial')
    expect(partial.preview).not.toBeNull()
    expect(partial.preview!.items).toHaveLength(2)
    expect(partial.counts.choice).toMatchObject({ requested: 5, available: 2, actual: 2, shortfall: 3 })
    expect(partial.counts.fill_blank.shortfall).toBe(0)
    await expect(page.getByRole('heading', { name: '题量不足' })).toBeVisible()
    await expect(page.getByRole('button', { name: '保存试卷' })).toBeEnabled()

    // 空知识点：真实零候选 → empty，没有空卷也没有保存入口。
    await page.getByRole('checkbox', { name: SEED_QUADRATIC_NAME }).uncheck()
    await page.getByRole('checkbox', { name: SEED_EMPTY_NAME }).check()
    await setCounts(page, { choice: 1, fill_blank: 0, subjective: 0, proof: 0 })
    const empty = await generatePreview(page)
    expect(empty.result_status).toBe('empty')
    expect(empty.preview).toBeNull()
    expect(empty.counts.choice).toMatchObject({ requested: 1, available: 0, actual: 0, shortfall: 1 })
    await expect(page.getByText('没有匹配题目')).toBeVisible()
    await expect(page.getByRole('button', { name: '保存试卷' })).toHaveCount(0)

    // partial 预览仍可真实保存：用 API 保存，避免依赖保存后的界面状态。
    const saveResponse = await request.post(`${PREVIEWS}/${partial.preview!.id}/save`, {
      data: { title: '隔离E2E·部分卷', preview_hash: partial.preview!.preview_hash },
    })
    expect(saveResponse.status()).toBe(200)
    const savedPartial: PaperView = await saveResponse.json()
    expect(savedPartial.state).toBe('saved')
    expect(savedPartial.result_status).toBe('partial')
    expect(savedPartial.items).toHaveLength(2)
    expect(savedPartial.items.map((item) => item.snapshot))
      .toEqual(partial.preview!.items.map((item) => item.snapshot))
  })

  test('真实保存、刷新不重复生成、仅本人可见，删除原题后快照与私图字节不变', async ({ page, request }, testInfo) => {
    test.skip(testInfo.project.name !== 'chromium', '来源删除只在 chromium 串行执行一次，避免二次删除种子题')
    const identity = await readIdentity(request)
    await page.goto('/paper-composer')

    await setCounts(page, { choice: 2, fill_blank: 0, subjective: 0, proof: 0 })
    const posts: string[] = []
    page.on('request', (event) => {
      if (event.url().endsWith(PREVIEWS) && event.method() === 'POST') posts.push(event.url())
    })

    const generated = await generatePreview(page)
    expect(generated.result_status).toBe('complete')
    const preview = generated.preview!
    expect(preview.items).toHaveLength(2)
    const sourceIds = preview.items.map((item) => item.source_question_id)
    // 3 道选择题里两道同指纹：只保留 ID 更小的图题，重复题不得成为独立候选。
    expect(new Set(sourceIds)).toEqual(new Set([SEED_CHOICE_FIGURE_ID, SEED_CHOICE_SECOND_ID]))
    expect(sourceIds).not.toContain(SEED_CHOICE_DUPLICATE_ID)

    const figureItem = preview.items.find((item) => item.source_question_id === SEED_CHOICE_FIGURE_ID)
    expect(figureItem, '图题必须来自固定种子').toBeTruthy()
    const figures = (figureItem!.snapshot.figures ?? []) as Array<{
      artifact_id: string
      role: string
      option_label: string | null
    }>
    // A/B 纯图选项 + 解答图 = 3 张独立私图资源；种子没有未绑定的题干图。
    expect(figures).toHaveLength(3)
    expect(figures.filter((figure) => figure.role === 'stem' && figure.option_label)
      .map((figure) => figure.option_label)).toEqual(['A', 'B'])
    const solutionFigure = figures.find((figure) => figure.role === 'solution' && figure.option_label === null)
    expect(solutionFigure, '解答图必须来自固定种子').toBeTruthy()

    const previewFigureUrl = (figureId: string) => (
      `${PREVIEWS}/${preview.id}/items/${figureItem!.id}/figures/${figureId}`
    )
    const figureImage = (figureId: string) => page.locator(`img[src*="${figureId}"]`)
    const previewBytes = new Map<string, Buffer>()
    for (const figure of figures) {
      previewBytes.set(figure.artifact_id, await imageBytes(request, previewFigureUrl(figure.artifact_id)))
    }
    expect(new Set([...previewBytes.values()].map((body) => body.toString('hex'))).size).toBe(3)

    // 图分区：种子只有 A/B 纯图选项与解答图，role=stem 的两张图就是 A/B 选项，
    // 必须全部且只出现在「题目选项」列表内，各私图资源在页面全局出现一次。
    const optionList = page.getByRole('list', { name: '题目选项' })
    await expect(optionList.getByRole('img')).toHaveCount(2)
    const stemFigures = figures.filter((figure) => figure.role === 'stem')
    expect(stemFigures.map((figure) => figure.option_label)).toEqual(['A', 'B'])
    for (const figure of stemFigures) {
      const image = figureImage(figure.artifact_id)
      // 选项列表是原生 ol（隐式 role=list，没有显式 role 属性），用作用域定位而不是 closest 属性选择器。
      await expect(image).toHaveCount(1)
      await expect(optionList.locator(`img[src*="${figure.artifact_id}"]`)).toHaveCount(1)
    }
    // 解答图在收起解析时不得出现，展开后才允许出现且必须真实解码。
    await expect(figureImage(solutionFigure!.artifact_id)).toHaveCount(0)
    await expectImagesDecoded(page)

    // 刷新只允许恢复 GET：不得再 POST 一次生成，且原 request_key 必须保留。
    const recoveryKey = `paper-composer:v1:${identity.user_id.toLowerCase()}`
    const beforeReload = await page.evaluate((key) => sessionStorage.getItem(key), recoveryKey)
    expect(beforeReload).not.toBeNull()
    const storedRequestKey = JSON.parse(beforeReload!).generation.request_key as string
    const postCountBeforeReload = posts.length
    const restoreGets = page.waitForResponse((response) => (
      response.request().method() === 'GET'
      && (response.url().endsWith(`${PREVIEWS}/${preview.id}`)
        || response.url().endsWith(`${PAPERS}/${preview.id}`))
    ))
    await page.reload()
    await restoreGets
    await expect(page.getByText(CHOICE_FIGURE_STEM, { exact: false }).first()).toBeVisible({ timeout: 15_000 })
    expect(posts.length, '刷新恢复不得重新生成').toBe(postCountBeforeReload)
    const afterReload = await page.evaluate((key) => sessionStorage.getItem(key), recoveryKey)
    expect(JSON.parse(afterReload!).generation.request_key).toBe(storedRequestKey)

    // 保存后列表只返回本人卷，且链接进入详情。
    const title = '隔离E2E·智能组卷'
    const saved = await savePreview(page, title)
    expect(saved.state).toBe('saved')
    expect(saved.title).toBe(title)
    expect(saved.items).toHaveLength(2)
    expect(saved.preview_hash).toBe(preview.preview_hash)
    expect(saved.items.map((item) => item.snapshot)).toEqual(preview.items.map((item) => item.snapshot))

    await page.getByRole('button', { name: '我的组卷' }).click()
    const link = page.getByRole('link', { name: title })
    await expect(link).toBeVisible()
    await expect(link).toHaveAttribute('href', `/paper-composer/${saved.id}`)
    await link.click()
    await expect(page.getByRole('heading', { name: title })).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText(CHOICE_FIGURE_STEM, { exact: false }).first()).toBeVisible()
    // 详情页收起解析时同样不得出现解答图。
    await expect(figureImage(solutionFigure!.artifact_id)).toHaveCount(0)

    // 另一身份（真实 JWT）看不到本人卷；admin 旁路也不扩大可见范围。
    const otherHeaders = { Authorization: `Bearer ${signE2EToken(OTHER_USER_ID, 'user')}` }
    const otherList = await request.get(`${PAPERS}?page=1&page_size=20`, { headers: otherHeaders })
    expect(otherList.status()).toBe(200)
    const otherListBody = await otherList.json()
    expect(otherListBody.items).toEqual([])
    expect(otherListBody.total).toBe(0)
    const otherDetail = await request.get(`${PAPERS}/${saved.id}`, { headers: otherHeaders })
    expect(otherDetail.status()).toBe(404)
    expect((await otherDetail.json()).error.code).toBe('RESOURCE_NOT_FOUND')

    // 本人列表分页参数与内容。
    const ownList = await request.get(`${PAPERS}?page=1&page_size=20`)
    expect(ownList.status()).toBe(200)
    const ownListBody = await ownList.json()
    expect(ownListBody.page).toBe(1)
    expect(ownListBody.page_size).toBe(20)
    expect(ownListBody.items.every((item: { state: string }) => item.state === 'saved')).toBe(true)
    expect(ownListBody.items.map((item: { id: string }) => item.id)).toContain(saved.id)

    // 详情快照与两来源图字节（saved 命名空间）与预览一致。
    const detail = await request.get(`${PAPERS}/${saved.id}`)
    expect(detail.status()).toBe(200)
    const beforeDelete: PaperView = await detail.json()
    expect(beforeDelete.items.map((item) => item.snapshot))
      .toEqual(preview.items.map((item) => item.snapshot))
    const savedFigureUrl = (figureId: string) => (
      `${PAPERS}/${saved.id}/items/${figureItem!.id}/figures/${figureId}`
    )
    const savedBytes = new Map<string, Buffer>()
    for (const figure of figures) {
      const body = await imageBytes(request, savedFigureUrl(figure.artifact_id))
      expect(body.toString('hex')).toBe(previewBytes.get(figure.artifact_id)!.toString('hex'))
      savedBytes.set(figure.artifact_id, body)
    }

    // 1440 与 390 两个视口：控件、公式、表格与图片都必须真实可用。
    await page.setViewportSize({ width: 1440, height: 900 })
    await expect(page.getByRole('heading', { name: title })).toBeVisible()
    await expectImagesDecoded(page)
    const wideOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(wideOverflow, '1440 下整页不得横向溢出').toBeLessThanOrEqual(0)
    await captureScreenshot(page, 'paper-detail-1440')

    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByRole('heading', { name: title })).toBeVisible()
    await expectImagesDecoded(page)
    const narrowOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(narrowOverflow, '390 下整页不得横向溢出').toBeLessThanOrEqual(0)
    await captureScreenshot(page, 'paper-detail-390')

    // 删除受控种子的源题（管理员测试身份），saved 快照、答案解析与私图必须原样保留。
    const deleted = await request.delete(`/api/v1/questions/${SEED_CHOICE_FIGURE_ID}`)
    expect(deleted.status(), '删除种子源题必须成功').toBe(200)

    await page.reload()
    await expect(page.getByRole('heading', { name: title })).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('历史来源已删除')).toBeVisible()
    await expect(page.getByText(CHOICE_FIGURE_STEM, { exact: false }).first()).toBeVisible()
    await expect(page.getByText('答案与解析').first()).toBeVisible()

    const afterDeleteResponse = await request.get(`${PAPERS}/${saved.id}`)
    expect(afterDeleteResponse.status()).toBe(200)
    const afterDelete: PaperView = await afterDeleteResponse.json()
    expect(afterDelete.items.map((item) => item.snapshot))
      .toEqual(beforeDelete.items.map((item) => item.snapshot))
    expect(afterDelete.items.find((item) => item.source_question_id === SEED_CHOICE_FIGURE_ID)!.source_available)
      .toBe(false)
    expect(afterDelete.items.find((item) => item.source_question_id === SEED_CHOICE_SECOND_ID)!.source_available)
      .toBe(true)
    expect(afterDelete.preview_hash).toBe(beforeDelete.preview_hash)

    // 私图资源独立于来源题：删除原题后字节完全不变。
    for (const figure of figures) {
      const body = await imageBytes(request, savedFigureUrl(figure.artifact_id))
      expect(body.toString('hex')).toBe(savedBytes.get(figure.artifact_id)!.toString('hex'))
    }
    await expectImagesDecoded(page)
    // 本题与另一道纯文字选择题同卷；必须展开“含解答图”的那道，不能取全页第一个开关。
    const figureArticle = page.locator('article').filter({ hasText: CHOICE_FIGURE_STEM })
    await expect(figureArticle).toHaveCount(1)
    await figureArticle.getByRole('button', { name: '答案与解析' }).click()
    await expect(figureArticle.getByText('配方得 y=(x−2)²−1', { exact: false })).toBeVisible()
    const solutionImage = figureImage(solutionFigure!.artifact_id)
    await expect(solutionImage).toHaveCount(1)
    await expect(solutionImage).toBeVisible()
    await expect.poll(() => solutionImage.evaluate((img) => (img as HTMLImageElement).naturalWidth)).toBeGreaterThan(0)
    await expectImagesDecoded(page)

    // 刷新详情页也不得重新生成或改变卷内容。
    const postsBeforeDetailReload = posts.length
    await page.reload()
    await expect(page.getByRole('heading', { name: title })).toBeVisible({ timeout: 15_000 })
    expect(posts.length).toBe(postsBeforeDetailReload)
  })
})
