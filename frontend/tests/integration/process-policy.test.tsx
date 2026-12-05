// 独立流程配置：只用 MSW，不发模型探测或真实业务写入。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'
import { ProcessPolicySettings } from '@/features/settings/ProcessPolicySettings'
import { ChatBindingPanel } from '@/features/settings/ChatBindingPanel'
import { getProcessPolicies, getProcessPolicy, updateProcessPolicy, type ProcessPolicyDto, type ChatBindingPurpose, type ModelBindingDto } from '@/lib/api'
import { server } from '../msw/server'

const BASE = 'http://localhost:3000/api/v1'
const policy = (purpose = 'question_layout'): ProcessPolicyDto => ({
  purpose, version: 3, parameters: { max_input_chars: 200000, timeout_seconds: 600, max_output_tokens: 32768, temperature: 0 },
  editable_fields: ['max_input_chars', 'timeout_seconds', 'max_output_tokens'],
  fixed_parameters: { temperature: 0, response_format: 'json_object', max_attempts: 1 },
  initialization_source: 'migration:approved-layout', created_at: '2026-10-10T00:00:00Z',
})
const purposes: ChatBindingPurpose[] = ['question_split', 'question_layout', 'question_extract_vision', 'question_extract_text', 'question_recognize_independent', 'question_recognition_compare', 'question_recognition_recheck', 'metadata_analyze', 'metadata_review']

it('uses independent list/GET/PATCH contracts without model parameters', async () => {
  const patch = vi.fn()
  server.use(
    http.get(`${BASE}/settings/process-policies`, () => HttpResponse.json([policy()])),
    http.get(`${BASE}/settings/process-policies/question_layout`, () => HttpResponse.json(policy())),
    http.patch(`${BASE}/settings/process-policies/question_layout`, async ({ request }) => { patch(await request.json()); return HttpResponse.json({ ...policy(), version: 4 }) }),
  )
  expect(await getProcessPolicies()).toEqual([policy()])
  expect(await getProcessPolicy('question_layout')).toEqual(policy())
  await updateProcessPolicy('question_layout', { version: 3, parameters: { timeout_seconds: 120 } })
  expect(patch).toHaveBeenCalledWith({ version: 3, parameters: { timeout_seconds: 120 } })
})

describe('purpose-scoped policies', () => {
  it.each(purposes)('renders editable fields only and PATCHes just the changed field for %s', async (purpose) => {
    const patch = vi.fn()
    const unexpected = vi.fn()
    server.use(
      http.get(`${BASE}/settings/process-policies/:purpose`, ({ params }) => HttpResponse.json(policy(String(params.purpose)))),
      http.patch(`${BASE}/settings/process-policies/:purpose`, async ({ request, params }) => {
        const body = await request.json(); patch(params.purpose, body)
        return HttpResponse.json({ ...policy(purpose), version: 4, parameters: { ...policy().parameters, timeout_seconds: 123 } })
      }),
      http.post(`${BASE}/settings/model-bindings/*`, () => { unexpected(); return HttpResponse.json({}) }),
    )
    const user = userEvent.setup()
    render(<><ProcessPolicySettings purpose={purpose} title={purpose} /><ProcessPolicySettings purpose="question_split" title="其他" /></>)
    const card = within(screen.getByRole('region', { name: `${purpose}流程设置` }))
    expect(await card.findByLabelText('输入字符预算（非 token）')).toHaveValue(200000)
    expect(card.queryByLabelText('输出预算（token）')).not.toBeInTheDocument()
    expect(card.queryByText(/max_output_tokens/)).not.toBeInTheDocument()
    expect(card.queryByRole('spinbutton', { name: /temperature/ })).not.toBeInTheDocument()
    // 只读执行约束收在「技术详情」折叠区里，先展开再核对文案。
    await user.click(card.getByText('技术详情'))
    expect(card.getByText(/不代表整任务仅调用一次/)).toBeVisible()
    fireEvent.change(card.getByLabelText('单次调用超时（秒）'), { target: { value: '123' } })
    await user.click(card.getByRole('button', { name: '保存流程设置' }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith(purpose, { version: 3, parameters: { timeout_seconds: 123 } }))
    expect(await card.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(within(screen.getByRole('region', { name: '其他流程设置' })).getByLabelText('单次调用超时（秒）')).toHaveValue(600)
    expect(unexpected).not.toHaveBeenCalled()
  })

  it('preserves policy drafts when active model props change', async () => {
    server.use(http.get(`${BASE}/settings/process-policies/:purpose`, () => HttpResponse.json(policy())))
    const copy = { noun: '定位模型', heading: '定位模型', description: '', empty: '', modelField: '模型', activateImpact: '', deactivateImpact: '', deleteImpact: '' }
    const props = { purpose: 'question_layout' as const, purposeDto: null, providers: [], copy, onRefresh: vi.fn() }
    const view = render(<ChatBindingPanel {...props} />)
    const input = await screen.findByLabelText('单次调用超时（秒）')
    fireEvent.change(input, { target: { value: '123' } })
    const historicalModel: ModelBindingDto = {
      id: 'historical-model', purpose: 'question_layout', provider_id: 'provider-old', model_name: 'old-model',
      config_version: 1, status: 'active', enabled: true, namespace_state: 'trusted', created_at: '', updated_at: '',
      parameters: { temperature: 0, top_p: 1, max_output_tokens: 4096, timeout_seconds: 120, max_attempts: 1, max_input_chars: 24000, response_format: 'json_object', prompt_version: 'split-v1', api_path: '/chat/completions' },
    }
    view.rerender(<ChatBindingPanel {...props} purposeDto={{ purpose: 'question_layout', active: historicalModel, ready: null, draft: null, versions: [historicalModel], latest_rebuild: null }} />)
    expect(screen.getByText('old-model')).toBeVisible()
    view.rerender(<ChatBindingPanel {...props} purposeDto={{ purpose: 'question_layout', active: null, ready: null, draft: null, versions: [], latest_rebuild: null }} />)
    expect(input).toHaveValue(123)
    expect(screen.getByLabelText('输入字符预算（非 token）')).toHaveValue(200000)
  })

  it('keeps edits and version on conflict without retrying an automatic overwrite', async () => {
    const patch = vi.fn(() => HttpResponse.json({ error: { code: 'CONFLICT', message: 'conflict' } }, { status: 409 }))
    server.use(http.get(`${BASE}/settings/process-policies/:purpose`, () => HttpResponse.json(policy())), http.patch(`${BASE}/settings/process-policies/:purpose`, patch))
    const user = userEvent.setup()
    render(<ProcessPolicySettings purpose="question_layout" title="定位" />)
    fireEvent.change(await screen.findByLabelText('单次调用超时（秒）'), { target: { value: '123' } })
    await user.click(screen.getByRole('button', { name: '保存流程设置' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('当前编辑已保留')
    expect(screen.getByLabelText('单次调用超时（秒）')).toHaveValue(123)
    expect(screen.getByRole('button', { name: '保存流程设置' })).toBeDisabled()
    expect(patch).toHaveBeenCalledOnce()
  })

  it('shows load failure without fabricated defaults and supports explicit retry', async () => {
    server.use(http.get(`${BASE}/settings/process-policies/:purpose`, () => new HttpResponse(null, { status: 503 })))
    const user = userEvent.setup()
    render(<ProcessPolicySettings purpose="question_layout" title="定位" />)
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument()
    server.use(http.get(`${BASE}/settings/process-policies/:purpose`, () => HttpResponse.json(policy())))
    await user.click(screen.getByRole('button', { name: '重新读取' }))
    expect(await screen.findByLabelText('单次调用超时（秒）')).toHaveValue(600)
  })
})

it('keeps the edited timeout on backend validation failure, and explicit reload cancellation keeps the draft', async () => {
  const patch = vi.fn(() => HttpResponse.json({ error: { code: 'VALIDATION_ERROR', message: 'timeout is invalid' } }, { status: 422 }))
  server.use(http.get(`${BASE}/settings/process-policies/:purpose`, () => HttpResponse.json(policy())), http.patch(`${BASE}/settings/process-policies/:purpose`, patch))
  const user = userEvent.setup()
  render(<ProcessPolicySettings purpose="question_layout" title="定位" />)
  fireEvent.change(await screen.findByLabelText('单次调用超时（秒）'), { target: { value: '123' } })
  await user.click(screen.getByRole('button', { name: '保存流程设置' }))
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.getByLabelText('单次调用超时（秒）')).toHaveValue(123)
  expect(patch).toHaveBeenCalledOnce()
  await user.click(screen.getByRole('button', { name: '重新读取' }))
  expect(screen.getByRole('dialog')).toBeVisible()
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' }))
  expect(screen.getByLabelText('单次调用超时（秒）')).toHaveValue(123)
  await user.click(screen.getByRole('button', { name: '重新读取' }))
  await user.click(screen.getByRole('button', { name: '放弃修改并重新读取' }))
  expect(await screen.findByLabelText('单次调用超时（秒）')).toHaveValue(600)
  expect(screen.getByRole('button', { name: '保存流程设置' })).toBeDisabled()
})

it('renders thinking_level select and PATCHes only thinking_level when changed', async () => {
  const withThinking: ProcessPolicyDto = {
    ...policy('question_layout'),
    parameters: { ...policy('question_layout').parameters, thinking_level: 'inherit' },
    editable_fields: ['max_input_chars', 'timeout_seconds', 'thinking_level'],
  }
  const patch = vi.fn()
  server.use(
    http.get(`${BASE}/settings/process-policies/question_layout`, () => HttpResponse.json(withThinking)),
    http.patch(`${BASE}/settings/process-policies/question_layout`, async ({ request }) => {
      const body = await request.json()
      patch(body)
      return HttpResponse.json({
        ...withThinking,
        version: 4,
        parameters: { ...withThinking.parameters, thinking_level: 'off' },
      })
    }),
  )
  const user = userEvent.setup()
  render(<ProcessPolicySettings purpose="question_layout" title="定位" />)
  const select = await screen.findByLabelText('思考强度')
  expect(select).toHaveValue('inherit')
  await user.selectOptions(select, 'off')
  await user.click(screen.getByRole('button', { name: '保存流程设置' }))
  await waitFor(() => expect(patch).toHaveBeenCalledWith({ version: 3, parameters: { thinking_level: 'off' } }))
  expect(await screen.findByText(/已保存，仅影响新任务/)).toBeVisible()
})

