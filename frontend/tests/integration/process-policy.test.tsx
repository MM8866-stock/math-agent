// 思考强度独立保存，流程约束由后端固定。
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'

import { ProcessPolicySettings } from '@/features/settings/ProcessPolicySettings'
import { getProcessPolicies, getProcessPolicy, updateProcessPolicy, type ProcessPolicyDto } from '@/lib/api'
import { server } from '../msw/server'

const POLICIES = 'http://localhost:3000/api/v1/settings/process-policies'
const VISION = POLICIES + '/question_extract_vision'
const fixed = {
  temperature: 0, top_p: 1, max_input_chars: 24_000, timeout_seconds: 120, max_attempts: 1,
  response_format: 'json_object', prompt_version: 'split-v1',
}
const policy: ProcessPolicyDto = {
  purpose: 'question_extract_vision', version: 3,
  parameters: { ...fixed, thinking_level: 'inherit' },
  editable_fields: ['thinking_level'], fixed_parameters: fixed,
  initialization_source: 'fixture', created_at: '2026-10-10T00:00:00Z',
}

function visionForm(stale = false) {
  return <ProcessPolicySettings purpose="question_extract_vision" title="视觉识别模型" stale={stale} />
}

describe('model role thinking settings', () => {
  it('reads the role’s policy and sends a versioned PATCH with only its thinking level', async () => {
    const patch = vi.fn()
    const saved = { ...policy, version: 4, parameters: { ...fixed, thinking_level: 'high' } }
    server.use(
      http.get(POLICIES, () => HttpResponse.json([policy])),
      http.get(VISION, () => HttpResponse.json(policy)),
      http.patch(VISION, async ({ request }) => {
        patch(await request.json())
        return HttpResponse.json(saved)
      }),
    )
    expect(await getProcessPolicies()).toEqual([policy])
    expect(await getProcessPolicy('question_extract_vision')).toEqual(policy)
    expect(await updateProcessPolicy('question_extract_vision', { version: 3, parameters: { thinking_level: 'high' } })).toEqual(saved)
    expect(patch).toHaveBeenCalledWith({ version: 3, parameters: { thinking_level: 'high' } })
  })

  it('shows no engineering parameters and preserves a thinking draft while saving is locked', async () => {
    const patch = vi.fn()
    server.use(
      http.get(VISION, () => HttpResponse.json(policy)),
      http.patch(VISION, async ({ request }) => {
        patch(await request.json())
        return HttpResponse.json({ ...policy, version: 4, parameters: { ...fixed, thinking_level: 'off' } })
      }),
    )
    const user = userEvent.setup()
    const view = render(visionForm())
    const select = await screen.findByRole('combobox', { name: '思考强度' })
    expect(select).toHaveValue('inherit')
    expect(screen.getAllByRole('combobox')).toEqual([select])
    expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByText('技术详情')).not.toBeInTheDocument()
    await user.selectOptions(select, 'off')
    view.rerender(visionForm(true))
    const save = screen.getByRole('button', { name: '保存思考强度' })
    expect(save).toBeDisabled()
    expect(select).toHaveValue('off')
    view.rerender(visionForm())
    await user.click(save)
    expect(await screen.findByText(/已保存，仅影响新任务/)).toBeVisible()
    expect(patch).toHaveBeenCalledExactlyOnceWith({ version: 3, parameters: { thinking_level: 'off' } })
  })

  it('keeps edits on conflict, prevents overwrite, and reloads only after the user discards the draft', async () => {
    let current = policy
    const patch = vi.fn(async ({ request }: { request: Request }) => {
      const body = await request.json()
      current = { ...policy, version: 4, parameters: { ...fixed, thinking_level: 'medium' } }
      return HttpResponse.json({ error: { code: 'CONFLICT', message: 'conflict', details: { body_version: body.version } } }, { status: 409 })
    })
    server.use(http.get(VISION, () => HttpResponse.json(current)), http.patch(VISION, patch))
    const user = userEvent.setup()
    render(visionForm())
    const select = await screen.findByRole('combobox', { name: '思考强度' })
    await user.selectOptions(select, 'off')
    const save = screen.getByRole('button', { name: '保存思考强度' })
    await user.click(save)
    expect(await screen.findByRole('alert')).toHaveTextContent('当前编辑已保留')
    expect(select).toHaveValue('off')
    expect(save).toBeDisabled()
    expect(patch).toHaveBeenCalledOnce()

    const reload = screen.getByRole('button', { name: '重新读取' })
    await user.click(reload)
    const confirmation = () => within(screen.getByRole('dialog', { name: /放弃本地修改/ }))
    await user.click(confirmation().getByRole('button', { name: '返回' }))
    expect(select).toHaveValue('off')
    await user.click(reload)
    await user.click(confirmation().getByRole('button', { name: '放弃修改并重新读取' }))
    await waitFor(() => expect(screen.getByRole('combobox', { name: '思考强度' })).toHaveValue('medium'))
    expect(screen.getByRole('button', { name: '保存思考强度' })).toBeDisabled()
  })

  it('keeps a rejected thinking draft available for editing', async () => {
    const patch = vi.fn(() => HttpResponse.json({ error: { code: 'VALIDATION_ERROR', message: 'invalid thinking level' } }, { status: 422 }))
    server.use(http.get(VISION, () => HttpResponse.json(policy)), http.patch(VISION, patch))
    const user = userEvent.setup()
    render(visionForm())
    const select = await screen.findByRole('combobox', { name: '思考强度' })
    await user.selectOptions(select, 'high')
    const save = screen.getByRole('button', { name: '保存思考强度' })
    await user.click(save)
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(select).toHaveValue('high')
    expect(save).toBeEnabled()
  })

  it('shows load failure without fabricated defaults and supports explicit retry', async () => {
    server.use(http.get(VISION, () => new HttpResponse(null, { status: 503 })))
    const user = userEvent.setup()
    render(visionForm())
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    server.use(http.get(VISION, () => HttpResponse.json(policy)))
    await user.click(screen.getByRole('button', { name: '重新读取' }))
    expect(await screen.findByRole('combobox', { name: '思考强度' })).toHaveValue('inherit')
  })
})

