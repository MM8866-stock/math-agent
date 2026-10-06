/** 离线生产包浏览器回归：拦截全部请求，不启动服务、不连接后端。先 next build --webpack。 */
import { chromium, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
const output = process.env.PI_SCRATCH_DIR
if (!output) throw new Error('PI_SCRATCH_DIR is required for screenshots')
const browser = await chromium.launch({ headless: true })
const page = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' })
const pageErrors = []
page.on('pageerror', (error) => pageErrors.push(error.message))
// 真正可解码的离线 demo 配图，不伪造成功的图片 load 事件。
await page.setContent('<canvas width="600" height="240"></canvas>')
const png = Buffer.from(await page.evaluate(() => {
  const canvas = document.querySelector('canvas'); const c = canvas.getContext('2d')
  c.fillStyle = 'white'; c.fillRect(0, 0, 600, 240); c.strokeStyle = '#334155'; c.strokeRect(40, 40, 160, 150)
  c.font = '24px sans-serif'; c.fillStyle = '#334155'; c.fillText('Demo: Q3 / Q4 / Q17', 240, 100)
  return canvas.toDataURL('image/png').split(',')[1]
}), 'base64')
const hash = 'a'.repeat(64), content = 'b'.repeat(64)
const review = { comparison_status: 'conflicted', recheck_status: 'uncertain', unresolved_count: 1, suggestion_source: 'recheck', evidence_path: '/question-candidates/c1/recognition-review' }
const figure = { artifact_id: 'fig-1', path: '/api/v1/question-candidates/c1/figures/fig-1', role: 'stem' }
const stem = '离线 demo 第 1/2 题 $x_1^2$\n\n| 项目 | 值 |\n| --- | --- |\n| 第 17 题 | 3 |' + `\n![第17题配图](${figure.path})`
const candidate = { id: 'c1', version: 1, status: 'review_required', question_type: 'subjective', stem_text: stem, options_json: null, answer_text: null, solution_text: null, formulas: ['$x_1^2$'], figures: [figure], content_fingerprint: hash, embedding_status: null, hard_gate_failed: true, duplicate_of_question_id: null, bundle_hash: hash, content_hash: content, split_evidence: { bundle_hash: hash, content_hash: content }, recognition_review: review }
const source = { source_type: 'zjw_question', candidate_id: 'c1', version: 1, question_key: 'q1', bundle_hash: hash, content_hash: content, input_fingerprint: hash, region_revision: null, bound_region_revision: null, crop_pdf_path: null, crop_pdf_sha256: null, parts: [{ part_id: 'stem', role: 'question', page_no: null, rect: null, image_sha256: hash, image_path: '/api/v1/question-candidates/c1/source-materials/parts/stem' }], field_refs: { stem_markdown: ['stem'] }, figure_assets: [], answer_state: 'source_absent', solution_state: 'source_absent' }
const detail = { candidate_version: 1, question_key: 'q1', source, a: { status: 'succeeded', seconds: 1, original: { raw: { stem_markdown: '$x_1$' } } }, b: { status: 'succeeded', seconds: 2, assets: [{ artifact_id: 'ocr-fig', sha256: hash, path: 'https://untrusted.example/do-not-fetch.png' }], original: { raw: { stem_markdown: '$x_2$' }, markdown: 'MinerU 离线 demo 原文' } }, comparison: { status: 'conflicted', conflicts: [{ id: 'long'.repeat(32), field: 'stem_markdown', a: { text: '$x_1$', start: 0, end: 5 }, b: { text: '$x_2$', start: 0, end: 5 } }] }, recheck: { status: 'uncertain', seconds: 3, call_count: 1, explanations: { unresolved: '无法确认下标，请人工核对' }, unresolved: ['unresolved'] } }
let evidenceFail = true
let imageFail = false
let calls = 0
let inherited = false
const binding = { id: 'bind', purpose: 'question_recognition_recheck', provider_id: 'p', model_name: 'vision', parameters: {}, config_version: 7, status: 'active', namespace_state: 'trusted', enabled: true }
const purpose = (name, active = null) => ({ purpose: name, active, ready: null, draft: null, versions: active ? [active] : [], latest_rebuild: null })
await page.route('**/*', async (route) => {
  const u = new URL(route.request().url())
  if (u.origin !== 'http://offline.test') return route.abort()
  const p = u.pathname
  const json = (value, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(value) })
  if (p.startsWith('/_next/')) {
    const target = path.resolve(root, '.next', p.slice('/_next/'.length))
    if (!target.startsWith(path.join(root, '.next') + path.sep)) return route.abort()
    return route.fulfill({ path: target, contentType: p.endsWith('.js') ? 'text/javascript' : p.endsWith('.css') ? 'text/css' : undefined })
  }
  if (p === '/reviews' || p === '/settings/models') return route.fulfill({ contentType: 'text/html', body: await readFile(path.join(root, '.next/server/app', `${p.slice(1)}.html`)) })
  if (p === '/api/v1/reviews') return json({ items: [{ ...candidate, review_route: 'required', paper_id: 'paper', paper_title: '离线 demo', question_no: '17', question_id: null, question_version: null, quality_status: null }], total: 1, page: 1, page_size: 20 })
  if (p.endsWith('/review-context')) return json({ candidate, paper: { id: 'paper', paper_title: '离线 demo', standard_file_id: null, source_url: null }, formal_question: null, source: { page_range: null, markdown_span: null, block_ids: null }, relation_id: null })
  if (p.endsWith('/recognition-review')) {
    calls++; await new Promise((resolve) => setTimeout(resolve, 150))
    return evidenceFail ? json({ detail: 'offline failure demo' }, 503) : json(detail)
  }
  if (p.endsWith('/source-comparison')) return json(source)
  if (p.includes('/source-materials/') || p.includes('/figures/') || p.includes('/recognition-review/assets/')) return imageFail ? json({ detail: 'missing image demo' }, 404) : route.fulfill({ contentType: 'image/png', body: png })
  if (p === '/api/v1/settings/model-providers') return json([{ id: 'p', name: '离线 demo provider', enabled: true, models: [{ id: 'vision', supports_chat: true, supports_images: true }, { id: 'text', supports_chat: true, supports_images: false }] }])
  if (p === '/api/v1/settings/model-bindings') return json([purpose('question_extract_vision', { ...binding, purpose: 'question_extract_vision', id: 'vision' }), purpose('question_recognition_recheck', inherited ? null : binding)])
  if (p.endsWith('/question_recognition_recheck/inherit')) {
    expect(route.request().postDataJSON()).toEqual({ version: 7 }); inherited = true
    return json({ purpose: 'question_recognition_recheck', inherited_from: 'question_extract_vision' })
  }
  // No request is allowed to reach a real service, including Next prefetch.
  return route.fulfill({ status: 404, body: 'offline fixture not provided' })
})
try {
  await page.goto('http://offline.test/reviews')
  await expect(page.getByRole('region', { name: '双路识别核验' })).toBeVisible()
  const preview = page.getByLabel('题干预览')
  await expect(preview.locator('.katex')).toHaveCount(1)
  await expect(preview.getByRole('table')).toHaveCount(1)
  await expect(preview.getByRole('img', { name: '第17题配图' })).toBeVisible()
  await expect(preview).not.toContainText('![第17题配图]')
  await expect(page.getByRole('img', { name: '原题 · 题面' })).toBeVisible()
  expect(await page.locator('img').evaluateAll((images) => images.every((image) => image.complete && image.naturalWidth > 0))).toBe(true)
  expect(calls).toBe(0)
  const evidence = page.getByText('识别证据：A/B 原文、MinerU、冲突与耗时')
  await evidence.focus(); await page.keyboard.press('Enter')
  await expect(page.getByRole('status').filter({ hasText: '正在加载识别证据' })).toBeVisible()
  await expect(page.getByRole('button', { name: '重新读取证据' })).toBeVisible()
  evidenceFail = false
  await page.getByRole('button', { name: '重新读取证据' }).click()
  await expect(page.getByText('A · 独立视觉识别原文')).toBeVisible()
  await expect(page.getByText('MinerU 离线 demo 原文')).not.toBeVisible()
  await page.getByText('MinerU 证据配图（1）').click()
  await expect(page.getByRole('img', { name: 'MinerU 证据图 1' })).toBeVisible()
  await page.getByText('MinerU 证据配图（1）').click()
  await page.getByText('MinerU 证据配图（1）').click()
  await expect(page.getByRole('img', { name: 'MinerU 证据图 1' })).toBeVisible()
  expect(await page.getByRole('img', { name: 'MinerU 证据图 1' }).evaluate((image) => image.complete && image.naturalWidth > 0)).toBe(true)
  await page.getByText('冲突清单与比较依据').click()
  await page.getByRole('button', { name: '编辑题目', exact: true }).click()
  await page.getByRole('button', { name: '编辑题干源码' }).click()
  await page.getByRole('textbox', { name: '题干', exact: true }).fill('人工修订，不被证据覆盖')
  for (const width of [390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await page.screenshot({ path: path.join(output, `recognition-review-${width}.png`), fullPage: true })
  }
  await expect(page.getByRole('textbox', { name: '题干', exact: true })).toHaveValue('人工修订，不被证据覆盖')
  imageFail = true
  await page.reload()
  await expect(page.getByText('确认材料没有加载完成，不能据此通过。', { exact: true })).toBeVisible()
  await page.goto('http://offline.test/settings/models')
  await page.getByRole('button', { name: '裁剪模型', exact: true }).click()
  const recheck = page.getByRole('region', { name: '一次视觉复核模型配置', exact: true })
  await expect(recheck.getByText('独立配置', { exact: true })).toBeVisible()
  await recheck.getByRole('button', { name: '恢复继承' }).click()
  await page.getByRole('button', { name: '确认恢复继承' }).click()
  await expect(recheck.getByText('继承当前视觉配置：vision')).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: path.join(output, 'recognition-settings-390.png'), fullPage: true })
  expect(pageErrors).toEqual([])
  console.log('PASS offline production browser: evidence lazy/error/retry, keyboard, formulas, table, decoded images/failure, edit preservation, 390/768/1440 widths, reduced motion, inheritance; no server/network backend')
} finally {
  await browser.close()
}
