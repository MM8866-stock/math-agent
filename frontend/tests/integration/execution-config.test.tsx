import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ImportExecutionConfig } from '@/features/imports/ExecutionConfig'
import { ReprocessDialog } from '@/features/imports/ReprocessDialog'
import { getImportExecutionConfig, getReprocessConfig, type ExecutionConfigSummary, type ReprocessConfigDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const summary = (value = '200000'): ExecutionConfigSummary => ({
  schema: 'execution-config-v1', complete: true, source: 'recorded', warnings: [],
  values: [{ key: 'process.question_layout.max_input_chars', label: '定位输入字符预算', value, source: 'process_policy:v3' }],
})
const preview = (): ReprocessConfigDto => ({ original: summary('24000'), current: summary(), can_inherit: true, inherit_reason: null, current_error: null })
const options = { modes: [], layout: {}, mineru_region: { pipeline_version: 'mineru-region-v1', recognition_mode: 'mineru', recognition_strategy: 'rule-assembly-ai-review-v1', review_policy: 'ai-exception-review-v1', review_mode: 'automatic', model_name: null, review_model_name: 'review', enabled: true, available: true, configured: true } }
const submitButton = () => screen.getByRole('button', { name: '确认重新解析' })
const inherit = () => screen.getByRole('radio', { name: '沿用原配置' })
const current = () => screen.getByRole('radio', { name: '使用当前配置（默认）' })
const newFlow = () => screen.getByRole('radio', { name: '规则字段组装＋AI 图文审核（整卷 MinerU 定位）' })
function dialog(parentSource = 'local_upload') { render(<ReprocessDialog jobId="parent" mode="reparse" parentSource={parentSource} onClose={vi.fn()} onSubmitted={vi.fn()} />) }
function gate() {
  let resolve: () => void = () => undefined
  const promise = new Promise<void>((done) => { resolve = done })
  return { promise, resolve }
}
beforeEach(() => {
  server.use(
    http.get(`${BASE}/imports/recognition-options`, () => HttpResponse.json(options)),
    http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json(preview())),
  )
})

it('uses the read-only execution and mode/pipeline preview endpoints', async () => {
  const requests = vi.fn()
  server.use(
    http.get(`${BASE}/imports/parent/execution-config`, () => HttpResponse.json(summary())),
    http.get(`${BASE}/imports/parent/reprocess-config`, ({ request }) => { requests(new URL(request.url).searchParams.toString()); return HttpResponse.json(preview()) }),
  )
  expect(await getImportExecutionConfig('parent')).toEqual(summary())
  expect(await getReprocessConfig('parent', { mode: 'reparse', pipeline_version: 'mineru-region-v1' })).toEqual(preview())
  expect(requests).toHaveBeenCalledWith('mode=reparse&pipeline_version=mineru-region-v1')
})

it('lazily shows partial legacy values honestly, never substitutes current values or raw metadata', async () => {
  const read = vi.fn(() => HttpResponse.json({ ...summary('24000'), complete: false, source: 'legacy', warnings: ['缺少原审核策略版本'], secret: 'not-for-ui', metadata: { body: 'not-for-ui' } }))
  server.use(http.get(`${BASE}/imports/parent/execution-config`, read))
  const user = userEvent.setup()
  render(<ImportExecutionConfig jobId="parent" />)
  expect(read).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '实际执行配置' }))
  expect(await screen.findByText('24000')).toBeVisible()
  expect(screen.getByText(/历史记录.*配置记录不完整/)).toBeVisible()
  expect(screen.getByText('缺少原审核策略版本')).toBeVisible()
  expect(screen.queryByText('200000')).not.toBeInTheDocument()
  expect(screen.queryByText('not-for-ui')).not.toBeInTheDocument()
})

describe('independent reprocess configuration choice', () => {
  it('keeps the parameter source independent: current mode can explicitly switch pipeline and submits both', async () => {
    const post = vi.fn()
    server.use(http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => { post(await request.json()); return HttpResponse.json({ id: 'child' }) }))
    const user = userEvent.setup()
    dialog()
    await waitFor(() => expect(submitButton()).toBeEnabled())
    expect(current()).toBeChecked()
    const comparison = within(screen.getByRole('region', { name: '配置差异对照' }))
    expect(comparison.getByText('24000')).toBeVisible()
    expect(comparison.getByText('200000')).toBeVisible()
    expect(comparison.getByText('不同')).toBeVisible()
    await user.click(inherit())
    expect(inherit()).toBeChecked()
    await user.click(current())
    await user.click(newFlow())
    expect(current()).toBeChecked()
    await waitFor(() => expect(submitButton()).toBeEnabled())
    await user.click(submitButton())
    await waitFor(() => expect(post).toHaveBeenCalledWith({ mode: 'reparse', configuration_mode: 'current', recognition_mode: 'mineru', pipeline_version: 'mineru-region-v1' }))
  })

  it('显式选择新流程后不能声称沿用原配置：沿用被禁用且不提交', async () => {
    const post = vi.fn()
    server.use(http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => { post(await request.json()); return HttpResponse.json({ id: 'child' }) }))
    const user = userEvent.setup()
    dialog()
    await waitFor(() => expect(submitButton()).toBeEnabled())
    await user.click(inherit())
    await user.click(newFlow())

    // 新流程不会自动替你切换参数来源，也不会把原配置当成新流程配置提交。
    expect(await screen.findByText(/已显式选择新流程，必须另选「使用当前配置」/)).toBeVisible()
    expect(inherit()).toBeDisabled()
    expect(inherit()).toBeChecked()
    expect(submitButton()).toBeDisabled()
    await user.click(submitButton())
    expect(post).not.toHaveBeenCalled()

    // 改回沿用父流程后恢复可提交，且不带任何流程覆盖。
    await user.click(screen.getByRole('radio', { name: /沿用父任务流程/ }))
    await waitFor(() => expect(submitButton()).toBeEnabled())
    await user.click(submitButton())
    await waitFor(() => expect(post).toHaveBeenCalledWith({ mode: 'reparse', configuration_mode: 'inherit' }))
  })

  it('keeps inherit independent from pipeline selection and submits the explicit mode', async () => {
    const post = vi.fn()
    server.use(http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => { post(await request.json()); return HttpResponse.json({ id: 'child' }) }))
    const user = userEvent.setup()
    dialog()
    await waitFor(() => expect(submitButton()).toBeEnabled())
    await user.click(inherit())
    expect(inherit()).toBeChecked()
    await user.click(submitButton())
    await waitFor(() => expect(post).toHaveBeenCalledWith({ mode: 'reparse', configuration_mode: 'inherit' }))
  })

  it('blocks submission while preview is loading', async () => {
    const pending = gate()
    const post = vi.fn()
    server.use(http.get(`${BASE}/imports/parent/reprocess-config`, async () => { await pending.promise; return HttpResponse.json(preview()) }), http.post(`${BASE}/imports/parent/reprocess`, post))
    const user = userEvent.setup()
    dialog()
    expect(submitButton()).toBeDisabled()
    await user.click(submitButton())
    expect(post).not.toHaveBeenCalled()
    await act(async () => pending.resolve())
    await waitFor(() => expect(submitButton()).toBeEnabled())
  })

  it('disables unavailable inherit while keeping default current ready', async () => {
    server.use(http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json({ ...preview(), can_inherit: false, inherit_reason: '原任务缺少 OCR 快照' })))
    dialog()
    expect(await screen.findByText(/原任务缺少 OCR 快照/)).toBeVisible()
    expect(inherit()).toBeDisabled()
    expect(current()).toBeChecked()
    expect(submitButton()).toBeEnabled()
  })

  it('disables unavailable current by default without auto-switching to inherit', async () => {
    server.use(http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json({ ...preview(), current: null, current_error: '当前模型未启用' })))
    const user = userEvent.setup()
    dialog()
    expect(await screen.findByText(/当前模型未启用/)).toBeVisible()
    expect(current()).toBeDisabled()
    expect(current()).toBeChecked()
    expect(inherit()).not.toBeChecked()
    expect(submitButton()).toBeDisabled()
    expect(screen.getByText('无法完整比较')).toBeVisible()
    await user.click(inherit())
    expect(submitButton()).toBeEnabled()
  })

  it('fails closed on preview error and can explicitly retry', async () => {
    server.use(http.get(`${BASE}/imports/parent/reprocess-config`, () => new HttpResponse(null, { status: 503 })))
    const user = userEvent.setup()
    dialog()
    expect(await screen.findByRole('alert')).toHaveTextContent('读取重处理配置预览失败')
    expect(submitButton()).toBeDisabled()
    server.use(http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json(preview())))
    await user.click(screen.getByRole('button', { name: '重新读取预览' }))
    await waitFor(() => expect(submitButton()).toBeEnabled())
  })

  it('invalidates a previously usable preview immediately when switching pipeline, ignores late success after failure', async () => {
    const pending = gate()
    let reads = 0
    server.use(http.get(`${BASE}/imports/parent/reprocess-config`, async ({ request }) => {
      reads += 1
      if (new URL(request.url).searchParams.has('pipeline_version')) { await pending.promise; return HttpResponse.json(preview()) }
      return reads === 1 ? HttpResponse.json(preview()) : new HttpResponse(null, { status: 503 })
    }))
    const user = userEvent.setup()
    dialog()
    await waitFor(() => expect(submitButton()).toBeEnabled())
    await user.click(newFlow())
    expect(submitButton()).toBeDisabled()
    await waitFor(() => expect(reads).toBe(2))
    await user.click(screen.getByRole('radio', { name: /沿用父任务流程/ }))
    expect(submitButton()).toBeDisabled()
    expect(await screen.findByRole('alert')).toHaveTextContent('不能使用旧预览提交')
    await act(async () => pending.resolve())
    expect(submitButton()).toBeDisabled()
    expect(screen.queryByRole('region', { name: '配置差异对照' })).not.toBeInTheDocument()
  })

  it('shows a final backend 422 without switching configuration mode or publishing', async () => {
    const post = vi.fn(() => HttpResponse.json({ error: { code: 'VALIDATION_ERROR', message: 'incompatible' } }, { status: 422 }))
    server.use(http.post(`${BASE}/imports/parent/reprocess`, post))
    const user = userEvent.setup()
    dialog()
    await waitFor(() => expect(submitButton()).toBeEnabled())
    await user.click(inherit())
    await user.click(submitButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('所选流程与配置不兼容')
    expect(inherit()).toBeChecked()
    expect(current()).not.toBeChecked()
    expect(post).toHaveBeenCalledOnce()
  })

  it('fails closed when recognition options fail even if the parameter preview succeeded', async () => {
    server.use(http.get(`${BASE}/imports/recognition-options`, () => new HttpResponse(null, { status: 503 })))
    dialog()
    expect(await screen.findByRole('alert')).toHaveTextContent('读取导入流程配置失败')
    expect(submitButton()).toBeDisabled()
  })
})

it('keeps an explicitly selected current mode unavailable after a changed preview, rather than falling back', async () => {
  const user = userEvent.setup()
  dialog()
  await waitFor(() => expect(submitButton()).toBeEnabled())
  await user.click(current())
  server.use(http.get(`${BASE}/imports/parent/reprocess-config`, () => HttpResponse.json({ ...preview(), current: null, current_error: '当前提供方已停用' })))
  await user.click(screen.getByRole('button', { name: '重新读取预览' }))
  expect(await screen.findByText(/当前提供方已停用/)).toBeVisible()
  expect(current()).toBeChecked()
  expect(current()).toBeDisabled()
  expect(inherit()).not.toBeChecked()
  expect(submitButton()).toBeDisabled()
})

it('submits current parameters for resplit independently of pipeline, but blocks unsupported parent pipelines', async () => {
  const post = vi.fn()
  server.use(http.post(`${BASE}/imports/parent/reprocess`, async ({ request }) => { post(await request.json()); return HttpResponse.json({ id: 'child' }) }))
  const user = userEvent.setup()
  const view = render(<ReprocessDialog jobId="parent" mode="resplit" onClose={vi.fn()} onSubmitted={vi.fn()} />)
  await waitFor(() => expect(current()).toBeEnabled())
  await user.click(current())
  await user.click(screen.getByRole('button', { name: '确认重新切题' }))
  await waitFor(() => expect(post).toHaveBeenCalledWith({ mode: 'resplit', configuration_mode: 'current' }))
  view.unmount()
  render(<ReprocessDialog jobId="parent" mode="resplit" parentPipeline="mineru-region-v1" onClose={vi.fn()} onSubmitted={vi.fn()} />)
  await waitFor(() => expect(current()).toBeEnabled())
  expect(screen.getByRole('button', { name: '确认重新切题' })).toBeDisabled()
  expect(screen.getByRole('alert')).toHaveTextContent('新版导入不能通过 Markdown 重新切题')
})
