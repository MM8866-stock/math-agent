// 审核角色按来源独立保存思考强度，重试策略由后端固定。

import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { AssignmentPanel } from '@/features/settings/AssignmentPanel'
import { ImportSecondaryReviewSwitch } from '@/features/settings/ImportSecondaryReviewSwitch'
import { ProcessPolicySettings } from '@/features/settings/ProcessPolicySettings'
import type { ModelProviderDto, ModelProviderModelDto, ProcessPolicyDto } from '@/lib/api'
import { server } from '../msw/server'

function providerWithModel(model: ModelProviderModelDto): ModelProviderDto {
  return {
    id: 'provider-1',
    name: 'workbuddy',
    provider_type: 'custom',
    api_url: 'https://example.invalid/v1',
    api_style: 'chat_completions',
    enabled: true,
    has_api_key: true,
    key_mask: '****1234',
    connection_status: 'succeeded',
    last_connection_tested_at: '2026-10-15T00:00:00Z',
    header_names: [],
    header_masks: {},
    version: 1,
    created_at: '2026-10-15T00:00:00Z',
    updated_at: '2026-10-15T00:00:00Z',
    models: [model],
  }
}

function modelDto(id: string, overrides: Partial<ModelProviderModelDto> = {}): ModelProviderModelDto {
  return {
    id,
    display_name: id,
    alias: null,
    context_window: 1_000_000,
    max_output_tokens: 128_000,
    thinking_levels: ['off', 'minimal', 'low', 'medium', 'high'],
    default_thinking_level: null,
    supports_reasoning: true,
    supports_chat: true,
    supports_embeddings: false,
    supports_images: true,
    supports_documents: null,
    supports_tools: false,
    supports_structured_output: false,
    supports_temperature: true,
    available_for_subagents: false,
    capabilities: {},
    source: 'remote',
    ...overrides,
  }
}

const REVIEW_POLICY = 'http://localhost:3000/api/v1/settings/process-policies/question_review'
const fixed = {
  temperature: 0,
  top_p: 1,
  timeout_seconds: 120,
  max_attempts: 5,
  max_input_chars: 64_000,
  retry_delay_seconds: 10,
  response_format: 'json_object',
  prompt_version: 'question-ai-review-v1',
}
const policy: ProcessPolicyDto = {
  purpose: 'question_review',
  version: 2,
  parameters: { ...fixed, pdf_thinking_level: 'minimal', zjw_thinking_level: 'off' },
  editable_fields: ['pdf_thinking_level', 'zjw_thinking_level'],
  fixed_parameters: fixed,
  initialization_source: 'fixture',
  created_at: '2026-10-15T00:00:00Z',
}

describe('一次审核模型的思考强度', () => {
  it('动态初审默认关闭，仅有明确的模型支持档位才能开启，保存布尔值和上限而不动其他配置', async () => {
    const user = userEvent.setup()
    const requests: unknown[] = []
    let saved: ProcessPolicyDto = { ...policy, editable_fields: [...policy.editable_fields, 'pdf_dynamic_thinking'] }
    server.use(
      http.get(REVIEW_POLICY, () => HttpResponse.json(saved)),
      http.patch(REVIEW_POLICY, async ({ request }) => {
        const body = await request.json() as Pick<ProcessPolicyDto, 'version' | 'parameters'>
        requests.push(body)
        saved = { ...saved, version: saved.version + 1, parameters: { ...saved.parameters, ...body.parameters } }
        return HttpResponse.json(saved)
      }),
    )
    render(<ProcessPolicySettings purpose="question_review" title="一次审核模型" model={modelDto('test-model')} />)
    const pdf = await screen.findByRole('combobox', { name: 'PDF 审核思考强度' })
    const toggle = screen.getByRole('checkbox', { name: 'PDF 动态初审' })
    const save = screen.getByRole('button', { name: '保存思考强度' })
    expect(toggle).not.toBeChecked()
    for (const level of ['minimal', 'inherit', 'off']) {
      await user.selectOptions(pdf, level)
      expect(toggle).toBeDisabled()
    }
    await user.selectOptions(pdf, 'high')
    expect(toggle).toBeEnabled()
    expect(toggle).not.toBeChecked()
    await user.click(toggle)
    await user.click(save)
    expect(await screen.findByText(/已保存，仅影响新建 PDF 任务的初审/)).toBeVisible()
    expect(toggle).toBeChecked()
    expect(requests).toEqual([{ version: 2, parameters: { pdf_thinking_level: 'high', pdf_dynamic_thinking: true } }])
    await user.selectOptions(pdf, 'inherit')
    expect(save).toBeDisabled()
    await user.click(toggle)
    await user.click(save)
    expect(await screen.findByText(/已保存，仅影响新建 PDF 任务的初审/)).toBeVisible()
    expect(requests[1]).toEqual({ version: 3, parameters: { pdf_thinking_level: 'inherit', pdf_dynamic_thinking: false } })
  })

  it('无可核实的模型档位时，不根据已选上限猜测动态初审能力', async () => {
    server.use(http.get(REVIEW_POLICY, () => HttpResponse.json({
      ...policy, editable_fields: [...policy.editable_fields, 'pdf_dynamic_thinking'],
      parameters: { ...policy.parameters, pdf_thinking_level: 'high', pdf_dynamic_thinking: false },
    })))
    render(<ProcessPolicySettings purpose="question_review" title="一次审核模型" model={null} />)
    expect(await screen.findByRole('checkbox', { name: 'PDF 动态初审' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存思考强度' })).toBeDisabled()
  })

  it('分别保存 PDF 和组卷网思考强度，固定重试策略没有编辑入口', async () => {
    const patch = vi.fn()
    let saved = policy
    server.use(
      http.get(REVIEW_POLICY, () => HttpResponse.json(saved)),
      http.patch(REVIEW_POLICY, async ({ request }) => {
        const body = await request.json() as { version: number; parameters: ProcessPolicyDto['parameters'] }
        patch(body)
        saved = { ...saved, version: saved.version + 1, parameters: { ...saved.parameters, ...body.parameters } }
        return HttpResponse.json(saved)
      }),
    )
    const user = userEvent.setup()
    render(<ProcessPolicySettings purpose="question_review" title="一次审核模型" />)
    const card = within(screen.getByRole('region', { name: '一次审核模型流程设置' }))
    const pdf = await card.findByRole('combobox', { name: 'PDF 审核思考强度' })
    const zjw = card.getByRole('combobox', { name: '组卷网审核思考强度' })
    const save = card.getByRole('button', { name: '保存思考强度' })
    expect(pdf).toHaveValue('minimal')
    expect(zjw).toHaveValue('off')
    expect(card.getAllByRole('combobox')).toEqual([pdf, zjw])
    expect(card.queryByRole('checkbox', { name: 'PDF 动态初审' })).not.toBeInTheDocument()
    expect(card.queryByRole('spinbutton')).not.toBeInTheDocument()
    expect(card.queryByText(/失败重试间隔|审核尝试上限/)).not.toBeInTheDocument()

    await user.selectOptions(pdf, 'low')
    await user.click(save)
    expect(await card.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(pdf).toHaveValue('low')
    expect(zjw).toHaveValue('off')

    await user.selectOptions(zjw, 'medium')
    await user.click(save)
    expect(await card.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(patch.mock.calls).toEqual([
      [{ version: 2, parameters: { pdf_thinking_level: 'low' } }],
      [{ version: 3, parameters: { zjw_thinking_level: 'medium' } }],
    ])
    expect(pdf).toHaveValue('low')
    expect(zjw).toHaveValue('medium')
  })

  it('只显示当前绑定模型向下兼容的思考强度选项，且不静默降级已保存的不兼容值', async () => {
    let saved = policy
    const patch = vi.fn()
    server.use(
      http.get(REVIEW_POLICY, () => HttpResponse.json(saved)),
      http.patch(REVIEW_POLICY, async ({ request }) => {
        const body = await request.json() as { version: number; parameters: ProcessPolicyDto['parameters'] }
        patch(body)
        saved = { ...saved, version: saved.version + 1, parameters: { ...saved.parameters, ...body.parameters } }
        return HttpResponse.json(saved)
      }),
    )
    const user = userEvent.setup()
    const offOnlyModel = modelDto('codex-aeon/gpt-6.2-astra', {
      supports_reasoning: false,
      thinking_levels: ['off'],
      default_thinking_level: 'off',
    })
    render(<AssignmentPanel
      onRefresh={vi.fn().mockResolvedValue(undefined)}
      providers={[providerWithModel(offOnlyModel)]}
      purposes={[{
        purpose: 'question_review',
        active: {
          id: 'binding-1',
          purpose: 'question_review',
          provider_id: 'provider-1',
          model_name: 'codex-aeon/gpt-6.2-astra',
          status: 'active',
          namespace_state: 'trusted',
          enabled: true,
          parameters: {
            temperature: 0,
            top_p: 1,
            max_output_tokens: 4096,
            timeout_seconds: 120,
            max_attempts: 1,
            max_input_chars: 64_000,
            response_format: 'json_object',
            prompt_version: 'split-v1',
            api_path: '/chat/completions',
          },
          fallback: null,
          config_version: 1,
          created_at: '2026-10-15T00:00:00Z',
          updated_at: '2026-10-15T00:00:00Z',
        },
        ready: null,
        draft: null,
        versions: [],
        latest_rebuild: null,
      }]}
    />)

    const reviewCard = within(screen.getByRole('region', { name: '一次审核模型' }))
    await user.click(reviewCard.getByRole('button', { name: '思考强度' }))

    const dialog = within(screen.getByRole('dialog', { name: '一次审核模型 · 思考强度' }))
    const pdf = await dialog.findByRole('combobox', { name: 'PDF 审核思考强度' })
    expect(pdf).toHaveValue('minimal')
    expect(dialog.getByRole('alert')).toHaveTextContent(/当前已保存「极低（minimal）」，但模型仅支持 off/)
    expect(within(pdf).getAllByRole('option').map((option) => ({
      value: (option as HTMLOptionElement).value,
      disabled: (option as HTMLOptionElement).disabled,
    }))).toEqual([
      { value: 'inherit', disabled: false },
      { value: 'off', disabled: false },
      { value: 'minimal', disabled: true },
    ])

    await user.selectOptions(pdf, 'off')
    await user.click(dialog.getByRole('button', { name: '保存思考强度' }))
    expect(await dialog.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(patch).toHaveBeenCalledWith({ version: 2, parameters: { pdf_thinking_level: 'off' } })
  })

  it('根据绑定模型的最高支持上限仅提供向下兼容的选项', async () => {
    server.use(http.get(REVIEW_POLICY, () => HttpResponse.json(policy)))
    render(
      <ProcessPolicySettings
        purpose="question_review"
        title="一次审核模型"
        model={modelDto('global:deepseek-v4.1-flash', {
          supports_reasoning: true,
          thinking_levels: ['off', 'minimal', 'low', 'medium', 'high'],
        })}
      />,
    )
    const card = within(screen.getByRole('region', { name: '一次审核模型流程设置' }))
    const pdf = await card.findByRole('combobox', { name: 'PDF 审核思考强度' })
    expect(card.getByText(/最高支持 高（high）（向下兼容：off \/ minimal \/ low \/ medium \/ high）/)).toBeVisible()
    expect(within(pdf).getAllByRole('option').map((option) => (option as HTMLOptionElement).value)).toEqual([
      'inherit', 'off', 'minimal', 'low', 'medium', 'high',
    ])
  })

  it('导入自动二审开关在模型卡片上默认开启，切换即保存，思考强度抽屉里不再重复', async () => {
    const user = userEvent.setup()
    const requests: unknown[] = []
    const secondaryUrl = 'http://localhost:3000/api/v1/settings/process-policies/question_secondary_review'
    let saved: ProcessPolicyDto = {
      purpose: 'question_secondary_review',
      version: 3,
      parameters: {
        temperature: 0,
        top_p: 1,
        timeout_seconds: 180,
        max_attempts: 1,
        max_input_chars: 64_000,
        retry_delay_seconds: 10,
        response_format: 'json_object',
        prompt_version: 'question-ai-review-secondary-v1',
        thinking_level: 'low',
        import_secondary_review_enabled: true,
      },
      editable_fields: ['thinking_level', 'import_secondary_review_enabled'],
      fixed_parameters: {
        temperature: 0,
        top_p: 1,
        timeout_seconds: 180,
        max_attempts: 1,
        max_input_chars: 64_000,
        retry_delay_seconds: 10,
        response_format: 'json_object',
        prompt_version: 'question-ai-review-secondary-v1',
      },
      initialization_source: 'fixture',
      created_at: '2026-10-15T00:00:00Z',
    }
    server.use(
      http.get(secondaryUrl, () => HttpResponse.json(saved)),
      http.patch(secondaryUrl, async ({ request }) => {
        const body = await request.json() as Pick<ProcessPolicyDto, 'version' | 'parameters'>
        requests.push(body)
        saved = { ...saved, version: saved.version + 1, parameters: { ...saved.parameters, ...body.parameters } }
        return HttpResponse.json(saved)
      }),
    )
    render(<>
      <ImportSecondaryReviewSwitch modelEnabled={false} />
      <ProcessPolicySettings purpose="question_secondary_review" title="二次审核模型" model={modelDto('gpt-6.3-astra')} />
    </>)
    const toggle = await screen.findByRole('checkbox', { name: '导入自动二次审核' })
    expect(await screen.findByRole('combobox', { name: '二次审核思考强度' })).toHaveValue('low')
    expect(screen.getAllByRole('checkbox', { name: '导入自动二次审核' })).toHaveLength(1)
    expect(toggle).toBeChecked()
    expect(screen.getByText(/当前模型未启用，实际不会执行/)).toBeVisible()
    await user.click(toggle)
    expect(await screen.findByText('已关闭，仅影响新建导入任务。')).toBeVisible()
    expect(toggle).not.toBeChecked()
    expect(requests).toEqual([{ version: 3, parameters: { import_secondary_review_enabled: false } }])
  })
})
