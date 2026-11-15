// 模块职责：真实隔离 E2E（真实 HTTP/JWT/快照字节，不 mock 响应）。
//
// 运行前提（runtime.ts + global-setup.ts 强制）：
// - E2E_START_BACKEND=1 且 E2E_DIFFICULTY_REFERENCE=1；metadata/composer 必须为 0。
// - 只连本机 questionbank_e2e、Redis 15 与 /tmp 下 math-agent-e2e-* storage。
// - reference application 关闭 AUTH_BYPASS，浏览器与 APIRequestContext 都必须携带真实 JWT。
// 本文件不替换创建/标注/图片响应；网络 drop 用例也只拦客户端接收，服务端仍是真实提交。

import { createHmac } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import path from 'node:path'

import { expect, request as playwrightRequest, test, type BrowserContext, type Page } from '@playwright/test'

const OWNER_ID = '00000000-0000-4000-8000-00000000a001'
const OTHER_USER_ID = '00000000-0000-4000-8000-00000000a002'
const OTHER_ADMIN_ID = '00000000-0000-4000-8000-00000000a003'

const SETS = '/api/v1/difficulty-calibration/sets'
const PROBE_MODULE = 'tests.difficulty_reference_e2e_probe'
const SOURCE_SENTINEL = 'SOURCE_ONLY_SENTINEL_DO_NOT_EXPOSE'
const MODEL_SENTINEL = 'MODEL_ONLY_SENTINEL_DO_NOT_EXPOSE'
const BLIND_QUESTION_KEYS = [
  'question_type', 'course_scope', 'stem_text', 'options', 'answer_text',
  'solution_text', 'notes_text', 'formulas', 'figures',
].sort()
const IDENTITY = '/api/v1/paper-composer/identity'
const REFERENCE_FLAG = 'E2E_DIFFICULTY_REFERENCE'

const E2E_SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR

function signE2EToken(userId: string, role: 'user' | 'admin', secret: string): string {
  const encode = (value: unknown) => Buffer.from(JSON.stringify(value)).toString('base64url')
  const header = encode({ alg: 'HS256', typ: 'JWT' })
  const now = Math.floor(Date.now() / 1000)
  const payload = encode({ user_id: userId, role, exp: now + 3600, iat: now })
  const signature = createHmac('sha256', secret).update(`${header}.${payload}`).digest('base64url')
  return `${header}.${payload}.${signature}`
}

function requireReferenceSecret(): string {
  const secret = process.env.JWT_SECRET
  if (!secret || secret.trim() === 'dev-secret-change-in-production') {
    throw new Error('reference E2E 需要显式 JWT_SECRET（runtime 已校验 >=32 非空白字节）')
  }
  return secret
}

function requireReferenceFlag(): void {
  if (process.env[REFERENCE_FLAG] !== '1') {
    throw new Error('difficulty-reference E2E 需要显式 E2E_DIFFICULTY_REFERENCE=1')
  }
}

function authorization(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}` }
}

async function waitForCreatePageReady(page: Page): Promise<void> {
  await expect(page.getByRole('heading', { name: '难度校准 · 本人参考批次' })).toBeVisible()
  await expect(page.getByRole('radio', { name: '仅必修' })).toBeVisible()
  await expect(page.getByRole('status', { name: '正在读取本人参考批次…' })).toHaveCount(0)
}

async function captureScreenshot(page: Page, name: string): Promise<void> {
  if (!E2E_SCREENSHOT_DIR) return
  await page.screenshot({ path: `${E2E_SCREENSHOT_DIR}/${name}.png`, fullPage: true })
}

/** 同一 owner 的独立浏览器上下文，模拟另一窗口；不共享 sessionStorage。 */
async function ownerContext(context: BrowserContext, token: string): Promise<BrowserContext> {
  const browser = context.browser()
  if (!browser) throw new Error('ownerContext 需要真实 browser')
  return browser.newContext({
    baseURL: 'http://localhost:3000',
    viewport: { width: 1440, height: 900 },
    extraHTTPHeaders: authorization(token),
  })
}

function requireProbeEnvironment(): { python: string, syncUrl: string, storageRoot: string } {
  const python = process.env.PYTHON_BIN
  const syncUrl = process.env.E2E_DATABASE_URL_SYNC
  const storageRoot = process.env.E2E_STORAGE_ROOT
  if (!python || !path.isAbsolute(python)) throw new Error('probe 需要显式 absolute PYTHON_BIN')
  if (!syncUrl?.includes('questionbank_e2e')) throw new Error('probe 需要 E2E_DATABASE_URL_SYNC=questionbank_e2e')
  if (!storageRoot) throw new Error('probe 需要 E2E_STORAGE_ROOT')
  return { python, syncUrl, storageRoot }
}

/** 通过真实 CLI 只读/受控修改隔离库；不连接 questionbank_test，不打印连接串。 */
interface PoolInspect {
  pool: Record<string, string | number>
  source_fields_digest: string
  counts: Record<string, number>
}

interface InspectionResource {
  resource_id: string
  position: number
  role: string | null
  option_label: string | null
  sha256: string
  disk_sha256: string | null
  disk_exists: boolean
  disk_matches: boolean
  storage_key: string
  mime_type: string
  size_bytes: number
}

interface InspectionEntry {
  entry: {
    id: string
    position: number
    source_question_id: string
    snapshot_id: string
    content_fingerprint: string | null
    label_version: number
  }
  snapshot: {
    id: string
    source_question_id: string
    source_version: number
    schema_version: number
    source_hash: string
    canonical_payload_hash: string
    payload: Record<string, unknown>
    created_at: string
  }
  resources: InspectionResource[]
  labels: Array<Record<string, unknown>>
}

interface Inspection {
  set: Record<string, unknown>
  entries: InspectionEntry[]
  counts: Record<string, number>
}

interface PoolMode {
  pool_mode: string
  kept_rows: string
  kept_unique_candidates: string
  expected_actual: string
  eligible_rows: string
}

interface ModifyResult {
  action: string
  source_question_id: string
}

interface GcResult {
  set_id: string
  grace_days: number
  only_reference: boolean
  preserved: boolean
  before: unknown
  after: unknown
  aged_snapshots: Array<{ snapshot_id: string, created_at: string, older_than_24h: boolean }>
  aged_resources: Array<{ resource_id: string, storage_key: string, mtime: string, created_at_older_than_24h: boolean, mtime_older_than_24h: boolean, older_than_24h?: boolean }>
  counts: Record<string, number>
}

function probe<T = Record<string, unknown>>(args: string[]): T {
  const { python, syncUrl, storageRoot } = requireProbeEnvironment()
  const result = spawnSync(python, ['-m', PROBE_MODULE, ...args], {
    cwd: path.resolve(process.cwd(), '..', 'backend'),
    env: {
      ...process.env,
      ENV: 'testing',
      DATABASE_URL_SYNC: syncUrl,
      STORAGE_ROOT: storageRoot,
    },
    encoding: 'utf8',
    timeout: 120_000,
  })
  if (result.status !== 0) {
    throw new Error(`probe ${args.join(' ')} 失败（exit ${result.status}）：${(result.stderr ?? '').slice(-400)}`)
  }
  const lines = (result.stdout ?? '').trim().split('\n').filter(Boolean)
  const last = lines[lines.length - 1]
  if (!last) throw new Error(`probe ${args.join(' ')} 没有 JSON 输出`)
  return JSON.parse(last) as T
}

function seedQuestionId(index: number): string {
  return `e2e10000-0000-4000-8000-${String(index).padStart(12, '0')}`
}

function entryOf(inspection: Inspection, index: number): InspectionEntry {
  const id = seedQuestionId(index)
  const found = inspection.entries.find((row) => row.entry.source_question_id === id)
  if (!found) throw new Error(`inspect 结果缺少第 ${index} 题`)
  return found
}

function snapshotFingerprint(row: InspectionEntry) {
  return {
    entry: row.entry,
    payload: row.snapshot.payload,
    source_hash: row.snapshot.source_hash,
    canonical_payload_hash: row.snapshot.canonical_payload_hash,
    resources: row.resources,
    labels: row.labels,
  }
}

/** 监听写请求；必须在 goto 之前注册，才能证明首屏 0 写。 */
function trackWrites(page: Page): string[] {
  const writes: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().includes('/difficulty-calibration/')) {
      writes.push(`${request.method()} ${request.url()}`)
    }
  })
  return writes
}

async function createBatch(
  page: Page,
  course: '必修＋选择性必修' | '仅必修' = '必修＋选择性必修',
): Promise<{ set_id: string, actual: number }> {
  await page.getByRole('radio', { name: course, exact: true }).check()
  const responsePromise = page.waitForResponse((response) => (
    response.url().endsWith(SETS) && response.request().method() === 'POST'
  ))
  await page.getByRole('button', { name: '建立约20题参考批次' }).click()
  const response = await responsePromise
  expect(response.status(), '真实创建必须成功').toBe(200)
  const body = await response.json()
  expect(body.reference_set.requested_count).toBe(20)
  return { set_id: body.reference_set.id, actual: body.reference_set.actual_count }
}

async function saveLabel(page: Page, grade: '不确定' | '困难', reason: string): Promise<void> {
  await page.getByRole('radio', { name: grade, exact: true }).check()
  await page.getByLabel('理由（可选，最多600字）').fill(reason)
  await page.getByRole('button', { name: '保存本题标注' }).click()
}

async function apiGet(context: BrowserContext, token: string, path: string) {
  if (!token) throw new Error('apiGet 需要显式 token；匿名请求用 anonymousRequest')
  const page = await context.newPage()
  const response = await page.request.get(`http://localhost:3000${path}`, { headers: authorization(token) })
  await page.close()
  return response
}

async function apiPost(context: BrowserContext, token: string, path: string, data: unknown) {
  if (!token) throw new Error('apiPost 需要显式 token；匿名请求用 anonymousRequest')
  const page = await context.newPage()
  const response = await page.request.post(`http://localhost:3000${path}`, {
    headers: authorization(token),
    data,
  })
  await page.close()
  return response
}

interface AnonymousResponse {
  status: number
  headers: Record<string, string>
  body: string
}

/** 用 Playwright 导出的 request 工厂创建匿名 context，验证产品鉴权而非继承 owner header。 */
async function anonymousRequest(path: string): Promise<AnonymousResponse> {
  const context = await playwrightRequest.newContext({ baseURL: 'http://localhost:3000' })
  try {
    const response = await context.get(path)
    return {
      status: response.status(),
      headers: response.headers(),
      body: await response.text(),
    }
  } finally {
    await context.dispose()
  }
}

async function firstFigure(page: Page, setId: string): Promise<{ entryId: string, figureId: string } | null> {
  const response = await page.request.get(`http://localhost:3000${SETS}/${setId}`)
  expect(response.status()).toBe(200)
  const body = await response.json()
  for (const entry of body.entries) {
    const figure = entry.question.figures?.[0]
    if (figure) return { entryId: entry.id, figureId: figure.artifact_id }
  }
  return null
}

test('本人 20 题批次、逐题修订与刷新无写请求（1440）', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const token = signE2EToken(OWNER_ID, 'user', secret)
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  const writes = trackWrites(target)

  await target.goto('/difficulty-calibration')
  await expect(target.getByRole('button', { name: '建立约20题参考批次' })).toBeVisible()
  expect(writes).toHaveLength(0)
  await waitForCreatePageReady(target)
  await captureScreenshot(target, 'difficulty-reference-create-1440')

  const { set_id: setId, actual } = await createBatch(target)
  expect(actual).toBe(20)
  await target.getByRole('link', { name: '开始本人盲审' }).click()
  await expect(target.getByRole('region', { name: '参考题盲审' })).toBeVisible()
  await expect(target.getByText(/未校准；先审核约20题/)).toBeVisible()
  // 默认折叠：按钮存在、展开区域不存在；展开后真实浏览器必须解码出 PNG。
  const solutionToggle = target.getByRole('button', { name: '展开答案与解析' })
  await expect(solutionToggle).toHaveAttribute('aria-expanded', 'false')
  await expect(target.getByRole('region', { name: '答案与解析' })).toHaveCount(0)
  // 抽样按 rank 排序，position 6 不等于 seed 第 6 题；只经只读 probe 定位来源，不把序号当身份。
  const inspected = probe<Inspection>(['inspect', '--set-id', setId])
  const pureImageRow = inspected.entries.find((row) => row.entry.source_question_id === seedQuestionId(6))
  if (!pureImageRow) throw new Error('seed 第 6 题未进入本批，无法验证解析图解码')
  const pureImagePosition = pureImageRow.entry.position
  const firstPosition = inspected.entries[0].entry.position
  await target.getByRole('button', { name: new RegExp(`^第 ${pureImagePosition} 题`) }).click()
  const sixth = target.getByRole('article', { name: `参考题 ${pureImagePosition}` })
  await sixth.getByRole('button', { name: '展开答案与解析' }).click()
  const solutionRegion = sixth.getByRole('region', { name: '答案与解析' })
  await expect(solutionRegion).toBeVisible()
  const solutionImage = solutionRegion.getByRole('img').first()
  await expect(solutionImage).toBeVisible()
  await expect.poll(async () => solutionImage.evaluate((node) => {
    const image = node as HTMLImageElement
    return image.complete && image.naturalWidth > 0 && image.naturalHeight > 0
  }), { timeout: 15_000 }).toBe(true)
  await sixth.getByRole('button', { name: '收起答案与解析' }).click()
  await expect(solutionRegion).toHaveCount(0)
  await target.getByRole('button', { name: new RegExp(`^第 ${firstPosition} 题`) }).click()
  await expect(target.getByText('实际 20 / 目标 20，缺口 0')).toBeVisible()

  await saveLabel(target, '不确定', '需要核对课程口径')
  await expect(target.getByRole('status')).toContainText('已保存修订 1')
  const beforeReload = writes.length
  await target.reload()
  await expect(target.getByRole('region', { name: '参考题盲审' })).toBeVisible()
  await expect(target.getByLabel('理由（可选，最多600字）')).toHaveValue('需要核对课程口径')
  expect(writes.length).toBe(beforeReload)

  await saveLabel(target, '困难', '需要核对课程口径')
  await expect(target.getByRole('status')).toContainText('已保存修订 2')
  await captureScreenshot(target, 'difficulty-reference-review-1440')

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  expect(detail.status()).toBe(200)
  expect((await detail.json()).entries[0].label_version).toBe(2)

  await context.close()
})

test('窄屏 390 仍可创建与逐题修订', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const token = signE2EToken(OWNER_ID, 'user', secret)
  const context = await ownerContext(page.context(), token)
  const narrow = await context.newPage()
  await narrow.setViewportSize({ width: 390, height: 844 })
  const writes = trackWrites(narrow)

  await narrow.goto('/difficulty-calibration')
  expect(writes).toHaveLength(0)
  await waitForCreatePageReady(narrow)
  await captureScreenshot(narrow, 'difficulty-reference-create-390')
  const { set_id: setId } = await createBatch(narrow)
  await narrow.getByRole('link', { name: '开始本人盲审' }).click()
  await expect(narrow.getByRole('region', { name: '参考题盲审' })).toBeVisible()
  await saveLabel(narrow, '不确定', '窄屏核对')
  await expect(narrow.getByRole('status')).toContainText('已保存修订 1')
  await captureScreenshot(narrow, 'difficulty-reference-review-390')

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  expect((await detail.json()).entries[0].label_version).toBe(1)
  await context.close()
})

test('两窗口同版本冲突：恰一条成功，另一条显式读新版本后新键提交', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const token = signE2EToken(OWNER_ID, 'user', secret)
  const first = await ownerContext(page.context(), token)
  const second = await ownerContext(page.context(), token)

  const creator = await first.newPage()
  await creator.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(creator)
  await creator.getByRole('link', { name: '开始本人盲审' }).click()
  await expect(creator.getByRole('region', { name: '参考题盲审' })).toBeVisible()

  const other = await second.newPage()
  await other.goto(`/difficulty-calibration/${setId}`)
  await expect(other.getByRole('region', { name: '参考题盲审' })).toBeVisible()

  await saveLabel(creator, '困难', '窗口一先保存')
  await expect(creator.getByRole('status')).toContainText('已保存修订 1')

  await saveLabel(other, '不确定', '窗口二基于旧版本')
  await expect(other.getByRole('alert').filter({ hasText: '标注版本已变化' })).toBeVisible()
  await expect(other.getByLabel('理由（可选，最多600字）')).toHaveValue('窗口二基于旧版本')
  await other.getByRole('button', { name: '读取当前修订（保留草稿）' }).click()
  await expect(other.getByRole('status').filter({ hasText: '已读取当前修订' })).toBeVisible()
  await expect(other.getByText('当前修订 1')).toBeVisible()
  await other.getByRole('button', { name: '按当前修订准备新请求' }).click()
  await other.getByRole('button', { name: '确认用新键提交当前草稿' }).click()
  await expect(other.getByRole('status')).toContainText('已保存修订 2')

  const detail = await apiGet(first, token, `${SETS}/${setId}`)
  expect((await detail.json()).entries[0].label_version).toBe(2)
  await first.close()
  await second.close()
})

test('创建响应被客户端丢弃但服务端已提交，刷新后同键核对恢复', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const token = signE2EToken(OWNER_ID, 'user', secret)
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  let dropped = 0
  let committedSetId = ''
  let committedBody: unknown
  let firstBody = ''
  let replayBody = ''

  await target.route(`**${SETS}`, async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    if (dropped > 0) {
      replayBody = route.request().postData() ?? ''
      await route.continue()
      return
    }
    dropped += 1
    firstBody = route.request().postData() ?? ''
    const response = await route.fetch()
    expect(response.status(), '服务端真实提交必须成功').toBe(200)
    committedBody = await response.json()
    committedSetId = (committedBody as { reference_set: { id: string } }).reference_set.id
    expect(committedSetId).toBeTruthy()
    await route.abort('failed')
  })

  const writes = trackWrites(target)
  await target.goto('/difficulty-calibration')
  await target.getByRole('radio', { name: '必修＋选择性必修' }).check()
  await target.getByRole('button', { name: '建立约20题参考批次' }).click()
  await expect(target.getByRole('region', { name: '上次提交待核对' })).toBeVisible()
  expect(dropped).toBe(1)
  expect(committedSetId).not.toBe('')

  await target.reload()
  await expect(target.getByRole('region', { name: '上次提交待核对' })).toBeVisible()
  const beforeVerify = writes.length
  await target.getByRole('button', { name: '核对上次提交' }).click()
  await expect(target.getByRole('link', { name: '开始本人盲审' })).toBeVisible()
  expect(writes.length).toBe(beforeVerify + 1)
  expect(replayBody, '核对必须复用完全相同的请求体').toBe(firstBody)
  const replayPayload = JSON.parse(replayBody) as Record<string, unknown>
  expect(Object.keys(replayPayload).sort(), 'CreateReferenceInput 只允许两键').toEqual(['course_scope', 'request_key'])
  expect(replayPayload.course_scope, '必修＋选择性必修的真实口径').toBe('hs_required_plus_selective')
  expect(String(replayPayload.request_key)).toMatch(/^[0-9a-f-]{36}$/)

  const detail = await apiGet(context, token, `${SETS}/${committedSetId}`)
  expect(detail.status()).toBe(200)
  await context.close()
})

test('标注响应被客户端丢弃但服务端已提交，刷新后同键核对且不重复追加', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const token = signE2EToken(OWNER_ID, 'user', secret)
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()

  await target.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(target)
  await target.getByRole('link', { name: '开始本人盲审' }).click()
  await expect(target.getByRole('region', { name: '参考题盲审' })).toBeVisible()

  let dropped = 0
  let firstBody = ''
  let replayBody = ''
  await target.route(`**${SETS}/${setId}/labels`, async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    if (dropped > 0) {
      replayBody = route.request().postData() ?? ''
      await route.continue()
      return
    }
    dropped += 1
    firstBody = route.request().postData() ?? ''
    const response = await route.fetch()
    expect(response.status(), '服务端真实标注必须成功').toBe(200)
    const body = await response.json()
    expect(body.label.version, '首次标注版本').toBe(1)
    await route.abort('failed')
  })

  await saveLabel(target, '不确定', '响应丢失后恢复')
  await expect(target.getByRole('region', { name: '上次提交待核对' })).toBeVisible()
  expect(dropped).toBe(1)

  await target.reload()
  await expect(target.getByRole('region', { name: '上次提交待核对' })).toBeVisible()
  await target.getByRole('button', { name: '核对上次提交' }).click()
  await expect(target.getByRole('status')).toContainText('已保存修订 1')
  expect(replayBody, '核对必须复用完全相同的标注请求体').toBe(firstBody)

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  expect((await detail.json()).entries[0].label_version).toBe(1)
  await context.close()
})

test('另一真实 JWT user/admin 看不到本人批次，缺/伪签 JWT 401', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const ownerToken = signE2EToken(OWNER_ID, 'user', secret)
  const userToken = signE2EToken(OTHER_USER_ID, 'user', secret)
  const adminToken = signE2EToken(OTHER_ADMIN_ID, 'admin', secret)
  const forgedToken = signE2EToken(OTHER_USER_ID, 'user', 'not-the-configured-secret')
  const context = await ownerContext(page.context(), ownerToken)
  const owner = await context.newPage()

  await owner.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(owner)
  await owner.getByRole('link', { name: '开始本人盲审' }).click()
  await expect(owner.getByRole('region', { name: '参考题盲审' })).toBeVisible()
  await saveLabel(owner, '困难', '本人标注')
  await expect(owner.getByRole('status')).toContainText('已保存修订 1')

  for (const [name, token] of [['user', userToken], ['admin', adminToken]] as const) {
    const list = await apiGet(context, token, `${SETS}?page=1&page_size=20`)
    expect(list.status(), `${name} 列表`).toBe(200)
    expect(await list.json()).toMatchObject({ items: [], total: 0 })
    expect((await apiGet(context, token, `${SETS}/${setId}`)).status(), `${name} 详情`).toBe(404)
    expect((await apiPost(context, token, `${SETS}/${setId}/labels`, {
      request_key: '00000000-0000-4000-8000-00000000b001',
      entry_id: '00000000-0000-4000-8000-00000000e001',
      content_hash: 'a'.repeat(64),
      expected_version: 0,
      grade: 'hard',
      reason: '越权尝试',
      contaminated: false,
      content_error: false,
      solution_conflict: false,
    })).status(), `${name} 标注`).toBe(404)
  }

  expect((await anonymousRequest(`${SETS}?page=1&page_size=20`)).status, '缺 token 401').toBe(401)
  expect((await apiGet(context, forgedToken, `${SETS}?page=1&page_size=20`)).status(), '伪签 401').toBe(401)
  expect((await apiGet(context, userToken, `${IDENTITY}`)).status()).toBe(200)

  const detail = await apiGet(context, ownerToken, `${SETS}/${setId}`)
  const figure = await firstFigure(owner, setId)
  expect(figure, '固定池必须包含可读取的 stem 图').not.toBeNull()
  if (!figure) throw new Error('unreachable')
  const url = `${SETS}/${setId}/entries/${figure.entryId}/figures/${figure.figureId}`
  expect((await anonymousRequest(url)).status, '无 token 图必须 401').toBe(401)
  const image = await apiGet(context, ownerToken, url)
  expect(image.status(), '本人图必须 200').toBe(200)
  expect(image.headers()['content-type']).toContain('image/png')
  expect(image.headers()['cache-control']).toContain('no-store')
  expect((await apiGet(context, userToken, url)).status(), '他人图必须 404').toBe(404)
  expect((await apiGet(context, forgedToken, url)).status(), '伪签图必须 401').toBe(401)
  expect(detail.status()).toBe(200)
  await context.close()
})

test('盲审 DOM 不出现来源/分数/模型哨兵，sessionStorage 不含题文与 JWT', async ({ page }) => {
  requireReferenceFlag()
  const secret = requireReferenceSecret()
  const token = signE2EToken(OWNER_ID, 'user', secret)
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()

  await target.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(target)
  await target.getByRole('link', { name: '开始本人盲审' }).click()
  await expect(target.getByRole('region', { name: '参考题盲审' })).toBeVisible()

  const bodyText = await target.locator('body').innerText()
  const storage = await target.evaluate(() => ({ ...window.sessionStorage }))
  const serialized = JSON.stringify(storage)
  const storageRoot = process.env.E2E_STORAGE_ROOT ?? ''
  const forbidden = [
    SOURCE_SENTINEL,
    MODEL_SENTINEL,
    'e2e10000-0000-4000-8000-',
    'difficulty_reference_e2e_seed',
    'e2e/',
    'difficulty_score',
    secret,
    ...(storageRoot ? [storageRoot] : []),
  ]
  for (const value of forbidden) {
    expect(bodyText, `DOM 不得出现 ${value}`).not.toContain(value)
    expect(serialized, `sessionStorage 不得出现 ${value}`).not.toContain(value)
  }

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  expect(detail.status()).toBe(200)
  await context.close()
})

// ---- 真实池 / 快照 / 资源 / GC：只经 probe CLI 读隔离库，不直连 questionbank_test ----

const SNAPSHOT_KEYS = [
  'answer_text', 'content_provenance', 'figures', 'formulas', 'grade', 'matching_basis',
  'metadata', 'notes_text', 'options_json', 'question_number', 'question_type',
  'solution_text', 'sources', 'stage', 'stem_text', 'subject',
].sort()

const SOURCE_COUNT_KEYS = [
  'questions', 'papers', 'paper_questions', 'composed_paper_items',
  'model_call_attempts', 'model_call_outcomes',
  'diagnostic_budget_counters', 'production_split_budget_counters',
]

const FROZEN_COUNT_KEYS = [
  'composer_snapshots', 'composer_resources',
  'reference_requests', 'reference_sets', 'reference_entries', 'reference_labels',
  'model_call_attempts', 'model_call_outcomes',
  'diagnostic_budget_counters', 'production_split_budget_counters',
]

test('真实池基线、常存排除与创建不写源/模型/任务/预算表', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()

  const before = probe<PoolInspect>(['pool-inspect'])
  const pool = before.pool
  expect(Number(pool.found_rows), '固定源题行数').toBe(28)
  expect(Number(pool.expected_rows), '固定源题期望行数').toBe(28)
  expect(Number(pool.qualified_rows_hs_required), 'full 必修合格行').toBe(24)
  expect(Number(pool.qualified_fingerprints_hs_required), 'full 必修唯一指纹').toBe(23)
  expect(Number(pool.qualified_rows_selective), 'full 选择性合格行').toBe(25)
  expect(Number(pool.qualified_fingerprints_selective), 'full 选择性唯一指纹').toBe(24)
  for (const index of [90, 91, 92]) {
    expect(pool[`excluded_${seedQuestionId(index)}`], `排除反例 ${index}`).not.toBe('NOT_EXCLUDED')
  }
  expect(before.source_fields_digest, '源题全字段 digest').toMatch(/^[0-9a-f]{64}$/)

  await target.goto('/difficulty-calibration')
  const { set_id: setId, actual } = await createBatch(target)
  expect(actual).toBe(20)

  const after = probe<PoolInspect>(['pool-inspect'])
  expect(after.source_fields_digest, '创建不得改源题').toBe(before.source_fields_digest)
  expect(after.pool, '创建不得改候选池').toEqual(before.pool)
  for (const key of SOURCE_COUNT_KEYS) {
    expect(after.counts[key], `创建不得写 ${key}`).toBe(before.counts[key])
  }

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  expect((await detail.json()).entries).toHaveLength(20)
  await context.close()
})

test('shortfall 池实际 6/20 缺 14，不回落 selective 24', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  const shortfall = probe<PoolMode>(['set-pool', '--mode', 'shortfall'])
  expect(shortfall.expected_actual, 'seed 独立统计的 shortfall 期望').toBe('6')
  try {
    await target.goto('/difficulty-calibration')
    const { set_id: setId, actual } = await createBatch(target, '仅必修')
    expect(actual, '实际 6 而非 selective 24').toBe(6)
    await expect(target.getByText('实际 6 / 目标 20，缺口 14')).toBeVisible()
    const detail = await apiGet(context, token, `${SETS}/${setId}`)
    const body = await detail.json()
    expect(body.reference_set).toMatchObject({ requested_count: 20, actual_count: 6, shortfall_count: 14 })
  } finally {
    probe(['set-pool', '--mode', 'full'])
    await context.close()
  }
})

test('empty 池不建批次、不给盲审链接、不回落其他课程', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  const empty = probe<PoolMode>(['set-pool', '--mode', 'empty'])
  expect(empty.expected_actual, 'empty 期望 0').toBe('0')
  try {
    await target.goto('/difficulty-calibration')
    await target.getByRole('radio', { name: '仅必修', exact: true }).check()
    const responsePromise = target.waitForResponse((response) => (
      response.url().endsWith(SETS) && response.request().method() === 'POST'
    ))
    await target.getByRole('button', { name: '建立约20题参考批次' }).click()
    const response = await responsePromise
    expect(response.status()).toBe(200)
    const requestBody = response.request().postDataJSON() as Record<string, unknown>
    expect(Object.keys(requestBody).sort(), 'CreateReferenceInput 只允许两键').toEqual(['course_scope', 'request_key'])
    expect(requestBody.course_scope, '必须按所选课程请求，不回落').toBe('hs_required')
    const body = await response.json()
    expect(body.reference_set).toBeNull()
    await expect(target.getByText('没有匹配的参考题，未建立空批次')).toBeVisible()
    await expect(target.getByRole('link', { name: '开始本人盲审' })).toHaveCount(0)
  } finally {
    probe(['set-pool', '--mode', 'full'])
    await context.close()
  }
})

test('固定池选中第 1 题、淘汰第 2 题、纯图第 6 题六图入批', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  await target.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(target)

  const inspection = probe<Inspection>(['inspect', '--set-id', setId])
  expect(inspection.entries).toHaveLength(20)
  expect(entryOf(inspection, 1).entry.position, '第 1 题必须入批').toBeGreaterThan(0)
  expect(() => entryOf(inspection, 2), '第 2 题同指纹必须被淘汰').toThrow(/缺少第 2 题/)
  const pureImage = entryOf(inspection, 6)
  expect(pureImage.resources, '纯图第 6 题六张图').toHaveLength(6)
  expect(pureImage.resources.filter((row) => row.role === 'stem'), '五张 stem').toHaveLength(5)
  expect(pureImage.resources.filter((row) => row.role === 'solution'), '一张 solution').toHaveLength(1)
  expect(pureImage.resources.filter((row) => row.option_label).map((row) => row.option_label).sort())
    .toEqual(['A', 'B', 'C', 'D'])
  for (const resource of pureImage.resources) {
    expect(resource.disk_exists, '资源文件必须存在').toBe(true)
    expect(resource.disk_matches, '磁盘 sha 必须与记录一致').toBe(true)
    expect(resource.size_bytes).toBeGreaterThan(0)
  }

  const q1 = entryOf(inspection, 1)
  expect(Object.keys(q1.snapshot.payload).sort()).toEqual(SNAPSHOT_KEYS)
  expect(q1.snapshot.payload.stem_text).toBeTruthy()
  expect(JSON.stringify(q1.snapshot.payload)).toContain(SOURCE_SENTINEL)
  expect(JSON.stringify(q1.snapshot.payload)).toContain(MODEL_SENTINEL)
  for (const row of inspection.entries) {
    expect(row.labels, '新批次不应有标注').toEqual([])
    expect(row.entry.label_version).toBe(0)
  }

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  const first = (await detail.json()).entries[0].question
  expect(Object.keys(first).sort(), '盲审 DTO 只允许 9 键').toEqual(BLIND_QUESTION_KEYS)
  const blindJson = JSON.stringify(await detail.json())
  expect(blindJson).not.toContain(SOURCE_SENTINEL)
  expect(blindJson).not.toContain(MODEL_SENTINEL)
  await context.close()
})

test('修改固定源题后已提交快照、资源字节与 hash 全部不变', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  await target.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(target)

  const before = probe<Inspection>(['inspect', '--set-id', setId])
  const digestBefore = probe<PoolInspect>(['pool-inspect']).source_fields_digest
  let after: Inspection | undefined
  try {
    const modified = probe<ModifyResult>(['modify-sources', '--set-id', setId, '--action', 'modify'])
    expect(modified.action).toBe('modify')
    expect(modified.source_question_id, 'probe 修改的是 rank 首位 entry 的来源题').toBe(
      before.entries[0].entry.source_question_id,
    )
    const digestAfter = probe<PoolInspect>(['pool-inspect']).source_fields_digest
    expect(digestAfter, '源题全字段确实已变化').not.toBe(digestBefore)
    after = probe<Inspection>(['inspect', '--set-id', setId])
  } finally {
    probe(['restore-sources'])
  }
  if (!after) throw new Error('修改源题后未取得 inspect')
  expect(after.entries).toHaveLength(20)
  for (const row of after.entries) {
    const prior = before.entries.find((item) => item.entry.id === row.entry.id)
    if (!prior) throw new Error(`缺少基线 entry ${row.entry.id}`)
    expect(snapshotFingerprint(row), `entry ${row.entry.id} 快照必须冻结`).toEqual(snapshotFingerprint(prior))
  }
  for (const key of FROZEN_COUNT_KEYS) expect(after.counts[key], `修改源题不得改 ${key}`).toBe(before.counts[key])
  for (const key of ['questions', 'papers', 'paper_questions']) {
    expect(after.counts[key], `modify 不改 ${key}`).toBe(before.counts[key])
  }
  await context.close()
})

test('删除纯图源题后快照与六张 PNG 仍存续', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  await target.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(target)

  const before = probe<Inspection>(['inspect', '--set-id', setId])
  let after: Inspection | undefined
  try {
    const deleted = probe<ModifyResult>(['modify-sources', '--set-id', setId, '--action', 'delete-pure-image'])
    expect(deleted.action).toBe('delete-pure-image')
    expect(deleted.source_question_id).toBe(seedQuestionId(6))
    after = probe<Inspection>(['inspect', '--set-id', setId])
  } finally {
    probe(['restore-sources'])
  }
  if (!after) throw new Error('删除源题后未取得 inspect')
  expect(after.entries).toHaveLength(20)
  for (const row of after.entries) {
    const prior = before.entries.find((item) => item.entry.id === row.entry.id)
    if (!prior) throw new Error(`缺少基线 entry ${row.entry.id}`)
    expect(snapshotFingerprint(row), `entry ${row.entry.id} 快照必须冻结`).toEqual(snapshotFingerprint(prior))
  }
  const pureImage = entryOf(after, 6)
  expect(pureImage.resources).toHaveLength(6)
  for (const resource of pureImage.resources) {
    expect(resource.disk_exists).toBe(true)
    expect(resource.disk_matches).toBe(true)
  }
  for (const key of FROZEN_COUNT_KEYS) expect(after.counts[key], `删除源题不得改 ${key}`).toBe(before.counts[key])
  expect(after.counts.questions, '源题必须真实减少 1').toBe(before.counts.questions - 1)
  expect(after.counts.paper_questions, '源题关联必须真实减少').toBeLessThan(before.counts.paper_questions)
  await context.close()
})

test('reference-only GC 过 24h 保留快照/资源与盲审访问', async ({ page }) => {
  requireReferenceFlag()
  const token = signE2EToken(OWNER_ID, 'user', requireReferenceSecret())
  const context = await ownerContext(page.context(), token)
  const target = await context.newPage()
  await target.goto('/difficulty-calibration')
  const { set_id: setId } = await createBatch(target)

  const before = probe<Inspection>(['inspect', '--set-id', setId])
  const gc = probe<GcResult>(['gc', '--set-id', setId, '--grace-days', '400'])
  expect(gc.set_id).toBe(setId)
  expect(gc.only_reference, '必须确认只被参考批次引用').toBe(true)
  expect(gc.preserved, 'GC 前后 canonical 指纹必须一致').toBe(true)
  expect(gc.before).toEqual(gc.after)
  expect(gc.aged_snapshots.length, '整批快照都应老化').toBe(20)
  for (const snapshot of gc.aged_snapshots) expect(snapshot.older_than_24h).toBe(true)
  expect(gc.aged_resources.length, '整批资源都应老化').toBeGreaterThan(0)
  for (const resource of gc.aged_resources) {
    expect(resource.created_at_older_than_24h, 'DB created_at 必须老化').toBe(true)
    expect(resource.mtime_older_than_24h, '文件 mtime 必须老化').toBe(true)
  }

  const after = probe<Inspection>(['inspect', '--set-id', setId])
  expect(after.entries).toHaveLength(20)
  for (const row of after.entries) {
    for (const resource of row.resources) {
      expect(resource.disk_exists, 'GC 后资源必须仍存在').toBe(true)
      expect(resource.disk_matches, 'GC 后字节必须仍一致').toBe(true)
    }
  }
  expect(after.counts).toEqual(before.counts)

  const detail = await apiGet(context, token, `${SETS}/${setId}`)
  expect(detail.status(), 'GC 后本人仍可读取').toBe(200)
  const figure = await firstFigure(target, setId)
  expect(figure, 'GC 后固定池仍应有可读图').not.toBeNull()
  if (!figure) throw new Error('unreachable')
  const figureUrl = `${SETS}/${setId}/entries/${figure.entryId}/figures/${figure.figureId}`
  expect((await apiGet(context, token, figureUrl)).status(), 'GC 后图片仍可读').toBe(200)
  await context.close()
})
