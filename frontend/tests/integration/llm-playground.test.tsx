import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'
import { LlmSplitTester } from '@/features/settings/LlmSplitTester'
import type { LlmBindingDto } from '@/lib/api'
import { server } from '../msw/server'

const binding: LlmBindingDto = {
  id: 'llm-draft', purpose: 'llm_analyzer', provider_id: 'provider', provider_revision_id: 'revision',
  model_name: 'split-model', parameters: { schema_version: 1, temperature: 0.1, max_tokens: 4096, timeout_seconds: 30, response_format: { type: 'json_object' } },
  config_version: 2, status: 'draft', namespace_state: 'trusted', enabled: true,
  prompt_version: 'model-hub-split-v1', output_schema_version: 'production-split-v1', fallback: null,
  created_at: '2026-09-11T00:00:00Z', updated_at: '2026-09-11T00:00:00Z',
}
const result = {
  binding_id: binding.id, revision_id: binding.provider_revision_id, config_version: 2,
  prompt_version: binding.prompt_version, output_schema_version: binding.output_schema_version,
  evaluation_only: true, output: '{}', parsed_json: { questions: [{ id: 'q', number: '1', stem: '$x^2$', options: [], answer: null, explanation: null, shared_context: [] }], excluded_ranges: [], unmatched_answer_ranges: [] },
  json_valid: true, schema_valid: true, output_truncated: false, error_code: null, tokens_used: 17, duration_ms: 20,
}

describe('LLM playground UI', () => {
  it('bounds all question previews together rather than granting each question a new node budget', async () => {
    server.use(http.post('*/api/v1/settings/playground/llm-test', () => HttpResponse.json({ ...result, parsed_json: { questions: Array.from({ length: 60 }, () => ({ stem: '- word\n'.repeat(60) })) } })))
    const user = userEvent.setup()
    render(<LlmSplitTester bindings={[binding]} />)
    await user.type(screen.getByRole('textbox', { name: '试卷文本' }), '1.A')
    await user.click(screen.getByRole('button', { name: '试算切题' }))
    expect(await screen.findByText('预览超限或公式不可解析，已显示纯文本。')).toBeVisible()
    expect(document.querySelectorAll('li').length).toBe(0)
  })

  it('rejects overlong input and does not submit disabled or auditor configurations', async () => {
    let calls = 0
    server.use(http.post('*/api/v1/settings/playground/llm-test', () => { calls++; return HttpResponse.json(result) }))
    const user = userEvent.setup()
    const view = render(<LlmSplitTester bindings={[binding]} />)
    fireEvent.change(screen.getByRole('textbox', { name: '试卷文本' }), { target: { value: 'x'.repeat(8001) } })
    await user.click(screen.getByRole('button', { name: '试算切题' }))
    expect(screen.getByRole('alert')).toHaveTextContent('8000')
    expect(calls).toBe(0)
    view.rerender(<LlmSplitTester bindings={[{ ...binding, enabled: false }, { ...binding, id: 'auditor', purpose: 'llm_auditor' }]} />)
    expect(screen.getByRole('button', { name: '试算切题' })).toBeDisabled()
  })
  it('sends only the selected binding and source and never persists content', async () => {
    let payload: unknown
    server.use(http.post('*/api/v1/settings/playground/llm-test', async ({ request }) => {
      payload = await request.json()
      return HttpResponse.json(result)
    }))
    const storage = vi.spyOn(localStorage, 'setItem')
    const user = userEvent.setup()
    const view = render(<LlmSplitTester bindings={[binding]} />)
    await user.type(screen.getByRole('textbox', { name: '试卷文本' }), '1. test-canary')
    await user.click(screen.getByRole('button', { name: '试算切题' }))
    expect(await screen.findByText('结构校验通过')).toBeVisible()
    expect(payload).toEqual({ binding_id: 'llm-draft', content: '1. test-canary', mode: 'split' })
    expect(screen.getByText('仅试算，未修改题库。')).toBeVisible()
    expect(document.querySelector('math')).not.toBeNull()
    expect(storage).not.toHaveBeenCalled()
    view.unmount()
    render(<LlmSplitTester bindings={[binding]} />)
    expect(screen.getByRole('textbox', { name: '试卷文本' })).toHaveValue('')
    storage.mockRestore()
  })

  it.each(['SPLIT_SCHEMA_INVALID', 'OUTPUT_TRUNCATED'])('does not show success for %s', async (code) => {
    server.use(http.post('*/api/v1/settings/playground/llm-test', () => HttpResponse.json({ ...result, schema_valid: false, output_truncated: code === 'OUTPUT_TRUNCATED', error_code: code, parsed_json: null, output: '<img src="https://evil.test/a" onerror="x">' })))
    const user = userEvent.setup()
    render(<LlmSplitTester bindings={[binding]} />)
    await user.type(screen.getByRole('textbox', { name: '试卷文本' }), '1.A')
    await user.click(screen.getByRole('button', { name: '试算切题' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(code === 'OUTPUT_TRUNCATED' ? '输出截断' : '结构校验失败'))
    expect(screen.queryByText('结构校验通过')).not.toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
  })
})
